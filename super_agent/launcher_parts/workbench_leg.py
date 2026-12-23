"""The workbench page as a launcher leg (#156).

Why this module exists
----------------------
``workbench_ui_serve`` was written for a human at a terminal: the port was
always ``0`` and the URL was printed once on stdout. A resident page has neither
of those — nobody reads the launcher's stdout, and a random port means the
address is lost the moment it starts. This module is the one place that turns
the same server into a leg: a fixed (configurable) port, the URL written to the
state directory, and a row that says why it is not serving.

Three rules are copied from :func:`super_agent.launcher_parts.host.register_readapi`
rather than invented, because the failure modes are identical:

* the server binds inside ``asyncio.to_thread`` — ``make_server`` is synchronous,
  and a 95 ms render on the loop would stall the engine and the bus legs;
* a port already held is **a row naming the port**, not a traceback that takes
  the host down;
* a leg that is off is registered as ``_null_service`` with ``last_error``
  filled — a missing row reads as "this launcher has no such leg".

Why no new web framework: the page handler is a synchronous ``ThreadingHTTPServer``
with one thread per request, so the render already runs off the loop. Rewriting
it on ``aiohttp`` would still have to wrap that render in ``to_thread`` and would
change 331 lines of handler plus 30 tests for nothing (#156 正文).
"""
from __future__ import annotations

import asyncio
import threading

from . import workbench_config_root as config_root_mod

#: The resident page's port. Fourth of the four loopback ports this launcher
#: binds (``58800`` bus, ``58731`` decide_watch, ``58732`` readapi, this one).
DEFAULT_PORT = 58733

#: The config section, a sibling of ``readapi``.
SECTION = "workbench_ui"

#: Where the URL is published. One line, rewritten on every start.
URL_FILE = "workbench_ui.url"

#: Same vocabulary ``readapi.enabled`` accepts. ``"on"`` when the key is absent:
#: the page is resident by default (user, 2026-11-29).
OFF_VALUES = ("off", "none", "0", "false")


class WorkbenchLegError(RuntimeError):
    """The leg cannot start, and the message is what the health row must carry.

    Raised rather than answered with a default host or port: a page silently
    listening somewhere nobody configured is the "looks configured, is not"
    failure this repository keeps paying for.
    """


def enabled(value) -> bool:
    """``"on"`` unless the value is one of :data:`OFF_VALUES`."""
    return str(value if value is not None else "on").strip().lower() not in OFF_VALUES


def settings(cfg: dict, *, loopback_hosts) -> tuple[str, int]:
    """``(host, port)`` from the config section, or a named refusal.

    ``loopback_hosts`` is passed in by the caller from
    ``workbench_ui_serve.LOOPBACK_HOSTS``: a second copy of "which addresses are
    loopback" is the two-answers failure, so this module holds no list of its own.
    """
    section = cfg.get(SECTION) or {}
    if not isinstance(section, dict):
        raise WorkbenchLegError(f"{SECTION} 应是对象，实际 {type(section).__name__}")
    host = str(section.get("host") or "127.0.0.1")
    if host not in loopback_hosts:
        raise WorkbenchLegError(
            f"{SECTION}.host 只允许 loopback（{', '.join(sorted(loopback_hosts))}），"
            f"实际 {host!r}")
    raw = section.get("port")
    if raw in (None, ""):
        return host, DEFAULT_PORT
    try:
        port = int(raw)
    except (TypeError, ValueError):
        raise WorkbenchLegError(f"{SECTION}.port 不是整数：{raw!r}") from None
    if not 0 < port < 65536:
        raise WorkbenchLegError(f"{SECTION}.port 越界（1-65535）：{port}")
    return host, port


def url_path(store) -> object:
    """``<state_dir>/workbench_ui.url`` — the one place the address is published."""
    return store.root / URL_FILE


def write_url(store, url: str) -> str:
    """Rewrite the URL file. The token lives here and nowhere else on disk.

    ``events.jsonl`` and ``health.json`` are refused on purpose: both are read by
    every other leg and by the page itself, so a token in either is a token in a
    log and in a screenshot. Windows has no POSIX ``600``, so the file inherits
    the directory's ACL — stated in the delivery, not pretended otherwise.
    """
    path = url_path(store)
    try:
        path.write_text(str(url) + "\n", encoding="utf-8")
    except OSError as exc:
        raise WorkbenchLegError(
            f"地址文件写不进去：{path}（{type(exc).__name__}: {exc}）") from None
    return str(path)


def _error_logger(store, action: str):
    """A callback that records a page failure **without** taking the host down.

    ``store.log_event`` is the engine's own stream, so the record lands beside
    every other host observation instead of in a fourth file.
    """
    def report(kind: str, message: str) -> None:
        try:
            store.log_event({"type": f"workbench_ui.{action}",
                             "error": f"{kind}: {message}"})
        except OSError:
            pass                                  # a log write must not crash a page
    return report


def _serve_guarded(server, report) -> None:
    """``serve_forever`` on this thread, and its failure recorded, never raised.

    A page is a convenience; the engine is the product. If the serving loop dies,
    the engine must keep its loop time and the dead page must leave a line. The
    thread is a daemon, so a stuck serve cannot hold the process past its budget.
    """
    try:
        server.serve_forever()
    except Exception as exc:                      # noqa: BLE001  a dead page is a report
        report(type(exc).__name__, str(exc))


async def serve(host: str, port: int, store, *, token: str | None = None,
                config_root=None, config_problem="", transport=None,
                engine_config=None, engine_config_source=""):
    """Bind, publish the URL, and serve on a daemon thread. Returns the server.

    Binding goes through ``asyncio.to_thread`` because ``make_server`` blocks;
    the URL is written **after** the bind, so a published address always names a
    listener that exists. A held port raises :class:`WorkbenchLegError` whose
    message contains the port number - that message is the health row.

    ``config_root`` is the workbench root the login gate reads (#194). It is a
    separate parameter from ``store`` on purpose: the state pages still read
    ``store.root``, and one root serving both questions is the defect itself.

    ``config_problem`` is non-empty when that root could not be resolved. The
    page still binds — an operator needs a page to see *why* — but every request
    answers 503 instead of falling through to the setup form (#194 QA P0-2).
    ``transport`` is what a submitted answer goes through (#181). ``None`` means
    "resolve it from **this runtime's** ``engine.at_send``" — deliberately **not**
    from ``config_root``, which is the login root and may name another deployment
    (QA P1-B: another deployment's ``at_send=on`` must not authorise this one).
    """
    from .. import workbench_ui_serve as serve_mod
    from .. import workbench_ui_view as view_mod

    report = _error_logger(store, "error")
    if transport is None:
        transport = config_root_mod.send_transport(store)
    try:
        server, chosen = await asyncio.to_thread(
            serve_mod.make_server, host=host, port=port, token=token,
            inspect=lambda: view_mod.inspect(
                inferred=store.root, engine_config=engine_config,
                engine_config_source=engine_config_source),
            allow_fixed_port=True, log_error=report,
            config=(config_root, config_problem), transport=transport)
    except OSError as exc:
        raise WorkbenchLegError(
            f"端口 {host}:{port} 被占用，工作台页面未启动：{exc}") from None
    thread = threading.Thread(target=_serve_guarded, args=(server, report),
                              name="workbench_ui", daemon=True)
    thread.start()
    write_url(store, serve_mod.url_of(server, chosen))
    return server


def unresolved_root(store) -> str:
    """Why the page cannot read this deployment, or ``""`` when it can.

    The page binds either way — a page that refuses to open when the root is
    wrong is a page nobody can use to see *why* it is wrong. But "serving" is not
    "working": a root that cannot be resolved means every request renders the
    same error, so the reason has to reach the health row as well as the browser.
    """
    from .. import workbench_ui_view as view_mod

    probe = view_mod.inspect(inferred=store.root)
    if probe.get("ok"):
        return ""
    return "；".join(probe.get("errors") or ["工作台根未解析"])


async def _shutdown(server) -> None:
    await asyncio.to_thread(server.shutdown)
    await asyncio.to_thread(server.server_close)


def register_workbench_ui(cfg, store, rn, *, runner_mod, budget, enable,
                          keep, transport=None, config_path=None) -> None:
    """Register the page leg, or a disabled row that says why it is off.

    ``transport`` reaches the bound server (#181): without it every answer stops
    at ``no_transport`` — the QA P0.
    """
    from .at_service import send_transport
    from .host import _null_service

    if enable is False:
        row = rn.register(SECTION, _null_service, kind=runner_mod.SERVICE,
                          budget=budget, enabled=False)
        row.health.last_error = "disabled"
        return
    section = cfg.get(SECTION) or {}
    if not enabled((section or {}).get("enabled") if isinstance(section, dict) else None):
        row = rn.register(SECTION, _null_service, kind=runner_mod.SERVICE,
                          budget=budget, enabled=False)
        row.health.last_error = "disabled"
        return

    from .. import workbench_ui_serve as serve_mod

    try:
        host, port = settings(cfg, loopback_hosts=serve_mod.LOOPBACK_HOSTS)
    except WorkbenchLegError as exc:
        # A configuration refusal is a row, not a crashed host: the other legs
        # still have work to do, and this one must say what it read.
        row = rn.register(SECTION, _null_service, kind=runner_mod.SERVICE,
                          budget=budget, enabled=False)
        row.health.last_error = str(exc)
        return

    chosen = send_transport(cfg.get("engine") or {}, transport)
    # The page is optional (#P4-1): a held port must not stop the engine, but
    # the failure stays in its row and makes the aggregate ``ready`` false.
    rn.register(SECTION, lambda stop_event: _body(
        stop_event, host=host, port=port, store=store, keep=keep, rn=rn,
        transport=chosen, engine_config=config_path), kind=runner_mod.SERVICE,
        budget=budget, severity="optional")


async def _body(stop_event, *, host, port, store, keep, rn, transport=None,
                engine_config=None) -> None:
    """The service body: serve until stop, then release the port.

    The bind failure is written onto the row **before** it is re-raised, because
    ``Component.serve`` re-raises a service failure and the row is what an
    operator reads: ``enabled=false`` plus a message naming the port is the
    "this leg is off, and here is why" story, in one place.

    A **successful** adoption and an inferred root are notes, not failures, so
    they go to ``config_problem`` — a field ``readapi.health_payload`` publishes
    without adding the leg to ``failures`` (#194 QA P0-1; same shape as
    ``session_problem``). ``last_error`` stays empty for a leg that is running.
    """
    health = rn.component(SECTION).health
    workbench, source, problem = config_root_mod.resolve(store)
    notes = [config_root_mod.adopt(store, workbench,
                                   _error_logger(store, "config"))]
    if source == "inferred":
        # The page guessed which deployment's password to read. It works, and the
        # operator has to know the guess happened — an inferred root that is the
        # wrong directory shows another deployment's login state.
        notes.append(f"配置与登录根是反推得到的（{workbench}）；"
                     "建议在 agent.json 写 engine.workbench_root")
    try:
        server = await serve(host, port, store, config_root=workbench,
                             config_problem=problem, transport=transport,
                             engine_config=engine_config,
                             engine_config_source=("argument"
                                                   if engine_config else "default"))
    except WorkbenchLegError as exc:
        health.last_error = str(exc)
        health.enabled = False
        raise
    # Serving but not reading is a state the row must show: ``enabled`` stays
    # true because the port is answering, and the reason rides in the optional
    # field so a "page is up" summary cannot hide a root that resolves to nothing.
    problem = problem or unresolved_root(store)
    health.config_problem = "；".join(note for note in [*notes, problem] if note)
    if keep is not None:
        keep[SECTION] = server
    try:
        await stop_event.wait()
    finally:
        await _shutdown(server)


__all__ = ["DEFAULT_PORT", "OFF_VALUES", "SECTION", "URL_FILE", "WorkbenchLegError",
           "enabled", "register_workbench_ui", "serve", "settings",
           "unresolved_root", "url_path", "write_url"]
