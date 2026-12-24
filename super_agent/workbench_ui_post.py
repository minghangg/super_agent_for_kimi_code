"""What ``POST`` answers: the configuration writes, and a questionnaire answer.

Why this module exists (#181)
-----------------------------
``workbench_ui_serve`` was at its 300-line target before the questionnaire
arrived, and a POST that now serves two families is the wrong thing to grow
there: the handler's job is "authorise, then hand over", and the two families do
not share a body shape (JSON for a plan, a form for an answer).

The order below is the guarantee, and it is the same for both:

1. **Host** and **credential** are checked by the handler before this module is
   reached — one place, one refusal each.
2. **The route** decides which family answers; a path in neither is a 405 that
   *names* both, so a caller reading the refusal learns what does accept a write.
3. **The family's own CSRF check** runs before its body is read: a refusal must
   not block on a body that is not coming.

They differ in exactly one thing, and it is a fact about browsers rather than a
preference: a ``curl`` caller can set ``X-SAFKC-WRITE``, a form cannot set a
header at all, so the questionnaire carries its value in the body.
"""
from __future__ import annotations

from . import workbench_ui_config_route as config_route
from . import workbench_ui_migration_route as migration_route
from . import workbench_ui_questions_write as questions_write
from . import workbench_ui_write as write_mod


def dispatch(handler) -> None:
    """Answer one POST; writes the response, returns nothing.

    Every branch ends in exactly one response. The 405 body lists the write
    routes of both families plus the questionnaire's pattern, because a caller
    that guessed wrong needs the list rather than a sentence saying "no".
    """
    path = handler.path.split("?", 1)[0]
    action = migration_route.route(path)
    if action is not None:
        migration_route.handle_post(handler, action)
        return
    found = config_route.route(path)
    if found is not None:
        config_route.handle_write_post(handler, found)
        return
    if config_route.upload_route(path):
        config_route.handle_upload(handler)
        return
    if config_route.export_route(path):
        config_route.export_post(handler)
        return
    found = write_mod.route(path)
    if found is not None:
        config_write(handler, found)
        return
    qid = questions_write.route(path)
    if qid is not None:
        answer(handler, qid)
        return
    write_mod.drain_body(handler)
    handler._json(405, {"error": "read-only surface",
                        "detail": "本路径只接受 GET；写操作只有 /api/config/... "
                                  "下的 preview/apply，以及 /questions/<id> 的作答",
                        "routes": write_mod.paths() + [
                            questions_write.PREFIX + "<问卷 id>"]})


def config_write(handler, found: tuple[str, str]) -> None:
    """One configuration write: the CSRF header, then the body, then the plan."""
    if not str(handler.headers.get(write_mod.CSRF_HEADER) or "").strip():
        write_mod.drain_body(handler)
        handler._json(403, {"error": "csrf header required",
                            "detail": f"写请求必须带 {write_mod.CSRF_HEADER} 头"})
        return
    operation, suffix = found
    try:
        body = write_mod.read_body(handler,
                                   max_body=write_mod.limit_for(operation))
    except write_mod.WriteError as exc:
        handler._json(exc.status, {"error": exc.code, "detail": exc.detail})
        return
    out = write_mod.dispatch(handler.server.inspection(), operation, suffix, body,
                             runtime_root=getattr(handler.server, "runtime_root", None))
    handler._json(write_mod.status_for(out), out)


def answer(handler, qid: str) -> None:
    """One questionnaire answer; the statuses match the standalone page."""
    try:
        code, body = questions_write.dispatch(
            handler, handler.server.gate, handler.server.inspection(), qid,
            handler.server.transport)
    except questions_write.FormError as exc:
        handler._json(exc.status, {"error": exc.code, "detail": exc.detail})
        return
    handler._html(code, body, extra=handler._cookie_header())


__all__ = ["answer", "config_write", "dispatch"]
