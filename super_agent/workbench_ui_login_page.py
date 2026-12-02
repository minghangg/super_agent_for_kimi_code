"""The login and first-password page (#176), in the shell every page shares.

Why this module exists
----------------------
W1 (:mod:`super_agent.workbench_ui_shell`) fixed the page layout: one head with
the eyebrow, the title, the login state and the nav; then ``<main>``; then a
footer. A login page is **not** an exception to that — it is the page where the
head's 「未登录」 line means the most — so it composes the same shell rather than
growing a document of its own.

Three modes, one renderer, because they are the same form with different fields
and different words:

* ``login`` — one field, for a deployment that has a password;
* ``setup`` — two fields, for the first password (判据 4: 「首次设置密码前」 the
  token still opens the page, and this is where the first one is set);
* ``broken`` — no form at all, because a form nobody can satisfy is worse than a
  sentence saying which file to fix.

The markup rules are the ones the page suite already enforces: no ``<script>``,
no external asset, one ``<h1>``, a caption on every table (there are none here),
and **every class already styled** — the login form reuses ``form.token`` and
``.grid`` rather than adding a family the stylesheet would have to learn.

Nothing here reads a password: the values arrive in a POST body and are rendered
back as *empty* inputs, so a refusal never echoes what was typed.
"""
from __future__ import annotations

import html

from .workbench_ui_shell import page, warnings

#: The three modes, spelled once so a caller cannot invent a fourth.
MODES = ("login", "setup", "broken")

#: What each mode calls itself in the page title.
TITLES = {"login": "登录", "setup": "设置登录密码", "broken": "密码配置读不出"}


def view(settings: dict, *, mode: str = "login", next_path: str = "/",
         nonce: str = "", message: str = "") -> dict:
    """Everything :func:`render` prints, as data.

    Split from the renderer for the reason every page here is: the view holds the
    decisions (which mode, what the head says, whether a message is a failure),
    the renderer only escapes. ``settings`` is the dict
    :func:`super_agent.workbench_ui_auth.settings` answers.
    """
    chosen = mode if mode in MODES else "login"
    return {"mode": chosen,
            "title": TITLES[chosen],
            "ok": bool(settings.get("ok", True)),
            "problem": str(settings.get("problem") or ""),
            "configured": bool(settings.get("configured")),
            "session_days": int(settings.get("session_days") or 30),
            "max_failures": int(settings.get("max_failures") or 5),
            "lockout_minutes": float(settings.get("lockout_minutes") or 15),
            "next_path": next_path if str(next_path).startswith("/") else "/",
            "nonce": str(nonce or ""),
            "message": str(message or "")}


def render(data: dict) -> str:
    """One login/setup/broken page."""
    mode = data["mode"]
    body = []
    if data["message"]:
        body.append(f'<p class="notices" role="alert">'
                    f'{html.escape(data["message"])}</p>')
    if mode == "broken":
        body.append(warnings([data["problem"] or "密码配置读不出"], level="登录"))
        body.append('<p class="hint">修好 <code>config/workbench_ui.json</code> 后刷新；'
                    '本页不会把它当作「没有密码」放行。</p>')
        return page(data["title"], "".join(body), logged_in=False)
    body.append(_form(data))
    body.append(_notes(data))
    return page(data["title"], "".join(body), logged_in=False)


def _form(data: dict) -> str:
    """The one form. ``next`` and ``nonce`` are hidden; the password is not echoed."""
    hidden = (f'<input type="hidden" name="next" '
              f'value="{html.escape(data["next_path"], quote=True)}">'
              f'<input type="hidden" name="nonce" '
              f'value="{html.escape(data["nonce"], quote=True)}">')
    if data["mode"] == "setup":
        return ('<h2>设置常驻登录密码</h2>'
                '<p class="hint">这个密码不再随引擎重启失效；只保存哈希，'
                '明文不落盘、不进日志与事件流。至少 8 个字符。</p>'
                '<form method="post" action="/login" class="token">'
                + hidden
                + '<label for="pw1">新密码</label>'
                  '<input id="pw1" name="password" type="password" required '
                  'autocomplete="new-password" aria-describedby="pw-hint">'
                  '<label for="pw2">再输一次</label>'
                  '<input id="pw2" name="confirm_password" type="password" required '
                  'autocomplete="new-password">'
                  '<p class="hint" id="pw-hint">设置后本页立即登录；'
                  f'之后连续错 {data["max_failures"]} 次将锁定 '
                  f'{_minutes(data["lockout_minutes"])}。</p>'
                  '<button type="submit">设置并登录</button></form>')
    return ('<h2>输入登录密码</h2>'
            '<form method="post" action="/login" class="token">'
            + hidden
            + '<label for="pw">登录密码</label>'
              '<input id="pw" name="password" type="password" required '
              'autocomplete="current-password" aria-describedby="pw-hint">'
              '<p class="hint" id="pw-hint">本机页面的常驻口令，不是 GitHub token；'
              '登录一次后浏览器会记住，直到密码失效或你登出。</p>'
              '<button type="submit">登录</button></form>')


def _notes(data: dict) -> str:
    """What the page promises, and the one way left in without a password."""
    body = ['<p class="hint">登录成功后浏览器保存一个签名 Cookie，'
            f'有效期 {data["session_days"]} 天；引擎重启不影响它，'
            + "改密码会让所有旧会话立即失效。</p>"]
    if data["configured"]:
        body.append('<p class="hint">忘记密码：删掉 '
                    '<code>config/workbench_ui.json</code> 里的 '
                    '<code>workbench_ui.password_hash</code> 后重启页面，'
                    '即可用启动时打印的 <code>?t=</code> 令牌进入并重设。</p>')
    else:
        body.append('<p class="hint">还没有密码：现在仍可用启动命令打印的 '
                    '<code>?t=</code> 令牌打开页面；设好后令牌不再放行。</p>')
    return "".join(body)


def _minutes(value: float) -> str:
    """``15`` -> 「15 分钟」, ``1.5`` -> 「1.5 分钟」; never a bare float repr."""
    return f"{value:g} 分钟"


__all__ = ["MODES", "TITLES", "render", "view"]
