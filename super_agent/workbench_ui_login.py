"""``POST /login``: verify a password, sign a session, count a failure (#176).

Why this module exists
----------------------
The gate (:mod:`super_agent.workbench_ui_gate`) answers "may this request
proceed". This module answers the other half — "here is a password, what now" —
and it is the only place in the page that reads a plaintext password. Two
behaviours make it worth a file of its own rather than a branch in the gate:

* **the first password is set from the page.** Before any password exists the
  form is a *setup* form (the password twice), and it writes through
  :mod:`super_agent.workbench_config_password`, so the file arrives via the same
  preview/confirm/rollback transaction as every other configuration write. The
  issue's 「首次设置密码前可用」 is what keeps ``?t=`` as the way in until someone
  sets one.
* **a failure is counted, and the count is announced.** A lockout the operator
  cannot see reads as "the page is broken", so each refusal says how many
  attempts remain.

**No branch writes the password anywhere.** It is not in an answer body, not in a
header, not in an event: the refusals name the field, never the value.
"""
from __future__ import annotations

from urllib.parse import parse_qs

from . import workbench_ui_cookie as cookie_mod
from . import workbench_ui_gate as gate_mod
from . import workbench_ui_lockout as lockout_mod
from . import workbench_ui_password as password_mod


def fields(body: bytes) -> dict:
    """The form body as ``name -> value``. First occurrence wins, like cookies."""
    parsed = parse_qs(body.decode("utf-8", "replace"))
    return {name: (values[0] if values else "") for name, values in parsed.items()}


#: Largest login body accepted. Two fields and a nonce; 8 KiB is generous and
#: small enough that a mistake cannot fill memory.
MAX_FORM = 8 * 1024


def read_form(handler) -> tuple[bytes | None, gate_mod.Answer | None]:
    """``(body, None)``, or ``(None, answer)`` when the body is refused.

    A cap before the read, the same rule :func:`super_agent.workbench_ui_write.read_body`
    follows: a client that declares 10 MiB is refused without a byte of it being
    read. The declared length is drained before answering so a client still
    sending its body sees a status line rather than a connection reset. The
    refusal is returned rather than sent here: one place in the handler writes
    answers, and a second writer is where a header goes missing.
    """
    raw_length = str(handler.headers.get("Content-Length") or "").strip()
    try:
        length = int(raw_length)
    except ValueError:
        drain(handler)
        return None, gate_mod.json_answer(
            411, {"error": "length_required", "detail": "登录表单必须带 Content-Length"})
    if length < 0 or length > MAX_FORM:
        drain(handler)
        return None, gate_mod.json_answer(
            413, {"error": "body_too_large",
                  "detail": f"登录表单上限 {MAX_FORM} 字节，实际声明 {length}"})
    return (handler.rfile.read(length) if length else b""), None


def drain(handler) -> int:
    """Discard the declared body. Re-exported: the gate's one import."""
    from . import workbench_ui_drain as drain_mod

    return drain_mod.drain_body(handler)


def _render(gate, mode: str, message: str, typed: dict) -> str:
    from . import workbench_ui_login_page as login_page

    return login_page.render(login_page.view(
        gate.settings(), mode=mode,
        next_path=gate_mod.same_site_path(typed.get(gate_mod.NEXT_FIELD)),
        nonce=gate.nonce, message=message))


def _refuse(gate, handler, status: int, code: str, message: str,
            typed: dict) -> gate_mod.Answer:
    """A refusal in the shape the caller asked for, with a fresh nonce cookie."""
    mode = "login" if gate.settings().get("configured") else "setup"
    if gate_mod.is_api(handler.path):
        return gate_mod.json_answer(status, {"error": code, "detail": message})
    return gate_mod.html(status, _render(gate, mode, message, typed),
                         cookie_mod.form_header(gate.nonce))


def submit(gate, handler, body: bytes) -> gate_mod.Answer:
    """Verify one submission; sign a session, or say why not.

    Order: settings, lock, nonce, then the password. The lock comes before the
    nonce so a locked client learns it is locked (a nonce refusal would send it
    back to a form it cannot submit), and the nonce comes before the password so a
    cross-site post never costs a counted attempt.
    """
    state = gate.settings()
    if gate.root_problem:
        # #194 QA P0-2: the setup form is not offered for an unresolved root, but
        # a client that carried an old page forward can still post. Answer 503
        # instead of failing inside ``Path(None)`` later.
        return gate.unavailable(handler.path, {"ok": False,
                                               "problem": gate.root_problem})
    if not state.get("ok"):
        return gate.unavailable(handler.path, state)
    typed = fields(body)
    client = gate.client(handler)
    waiting = gate.lockout(client).blocked_for()
    if waiting > 0:
        return _locked(gate, handler, waiting, state, typed)
    cookie = cookie_mod.values(handler.headers.get("Cookie") or "").get(
        cookie_mod.FORM)
    given = str(typed.get(gate_mod.NONCE_FIELD) or "")
    if not cookie or not given or not password_mod.equal(given, cookie):
        return _refuse(gate, handler, 403, "form_expired",
                       "表单已过期：请重新打开登录页（换了浏览器或 Cookie 被清）", typed)
    if not state.get("configured"):
        return _set_first(gate, handler, typed, state)
    return _check(gate, handler, typed, state, client)


def _set_first(gate, handler, typed: dict, state: dict) -> gate_mod.Answer:
    """判据 1: the setup form writes the password, then signs in with it.

    **The setup form requires this process's token.** Without that check the
    first-password page is an open door: the page binds loopback, but the issue's
    own threat model is a LAN, and whoever reached ``/login`` first would set the
    password and own the page. The token is on disk in ``workbench_ui.url``, so
    the operator has it; a stranger does not.
    """
    from . import workbench_config_password as password_op
    from . import workbench_config_service as service

    if not gate.token_ok(handler, _query_of(handler)):
        return _refuse(gate, handler, 401, "token_required",
                       "首次设置密码需要本进程的访问令牌：用启动命令打印的 ?t= 打开本页",
                       typed)
    plain = str(typed.get(gate_mod.PASSWORD_FIELD) or "")
    repeated = str(typed.get(gate_mod.CONFIRM_FIELD) or "")
    if plain != repeated:
        return _refuse(gate, handler, 400, "password_mismatch",
                       "两次输入的密码不一致", typed)
    problem = password_mod.policy_problem(plain)
    if problem:
        return _refuse(gate, handler, 400, "password_too_weak", problem, typed)
    made = service.apply(gate.root, {}, "password_set",
                         {password_op.PASSWORD_KEY: plain,
                          password_op.CONFIRM_KEY: repeated,
                          service.CONFIRM_KEY: True})
    if not made.get("ok"):
        detail = "；".join(str(e) for e in (made.get("errors") or ["密码没有保存"]))
        return _refuse(gate, handler, 400, "password_not_saved", detail, typed)
    saved = gate.settings()
    if not saved.get("configured"):
        # The write reported success and the file still has no hash: that is the
        # "looks configured, is not" failure, so it is refused loudly rather than
        # signing a session the next request would reject.
        return _refuse(gate, handler, 500, "password_not_read_back",
                       "密码写入后读不回哈希：检查 config/workbench_ui.json", typed)
    return _signed_in(gate, saved, gate_mod.same_site_path(
        typed.get(gate_mod.NEXT_FIELD)))


def _check(gate, handler, typed: dict, state: dict, client: str) -> gate_mod.Answer:
    plain = str(typed.get(gate_mod.PASSWORD_FIELD) or "")
    try:
        good = password_mod.verify(plain, state["hash"])
    except password_mod.PasswordHashError as exc:
        # A broken stored value is a deployment fault, not a wrong password:
        # answering "wrong password" would have the operator retyping a correct
        # one until the lockout fires.
        return gate_mod.json_answer(503, {"error": "password_hash_invalid",
                                          "detail": str(exc)})
    counter = gate.lockout(client)
    if good:
        counter.clear()
        return _signed_in(gate, state, gate_mod.same_site_path(
            typed.get(gate_mod.NEXT_FIELD)))
    counter.fail()
    waiting = counter.blocked_for()
    if waiting > 0:
        return _locked(gate, handler, waiting, state, typed)
    # The number comes from the counter that decides the lock, never from a
    # second read of the file: two sources for one threshold is how the page said
    # 「再错 0 次将锁定」 and then accepted three more attempts (QA 7357078547 P1).
    left = counter.attempts_left()
    message = f"密码不对；再错 {left} 次将锁定"
    if gate_mod.is_api(handler.path):
        return gate_mod.json_answer(401, {"error": "password_wrong",
                                          "detail": message, "attempts_left": left})
    return gate_mod.html(401, _render(gate, "login", message, typed))


def _query_of(handler) -> str:
    """The request's query string, for the token check inside a POST handler."""
    from urllib.parse import urlsplit

    return urlsplit(str(getattr(handler, "path", "") or "")).query


def _signed_in(gate, state: dict, next_path: str) -> gate_mod.Answer:
    """303 to ``next_path`` with the session cookie — never a body carrying a secret."""
    days = int(state.get("session_days") or 30)
    return gate_mod.Answer(303, "", "text/plain; charset=utf-8",
                           {"Location": next_path,
                            **cookie_mod.session_header(gate.session_value(state),
                                                        max_age=days * 86400)})


def _locked(gate, handler, waiting: float, state: dict,
            typed: dict) -> gate_mod.Answer:
    seconds = lockout_mod.retry_after(waiting)
    message = f"失败次数过多：{seconds} 秒后再试"
    if gate_mod.is_api(handler.path):
        return gate_mod.json_answer(429, {"error": "locked", "detail": message},
                                    {"Retry-After": str(seconds)})
    return gate_mod.html(429, _render(gate, "login", message, typed),
                         {"Retry-After": str(seconds),
                          **cookie_mod.form_header(gate.nonce)})


__all__ = ["MAX_FORM", "drain", "fields", "read_form", "submit"]
