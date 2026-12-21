"""The injections the launcher must supply to the consumer legs (ISS-132 C2/F).

``decide_watch`` has no default for any of these - it refuses to guess a path, a
transport or a shell - and the workbench used to inject them from outside this
repo. The launcher is a new host, so it needs its own implementation of each, and
putting them in one module keeps "what the host provides" reviewable in one place.

Four of them carry a rule that is easy to undo:

**``ps_json`` never raises.** Its only caller reads back a scheduled task; a
missing PowerShell is "cannot verify", not "the consumer leg dies".

**``windowless_python`` tells the truth when it falls back.** A registered task
that opens a console window is a defect people notice at login, so the note is
returned with the path instead of being dropped.

**``heartbeat`` binds the state root explicitly.** ``wss_heartbeat`` refuses to
guess one on purpose (an isolated instance once wrote production), so the
launcher passes the root it owns on every beat rather than at import time.

**``send_transport`` is the package's own console client** - the same call
``decide_watch`` made in the workbench. It is not a fixture and not a stub: the
fixture gates decide whether a send may leave the machine, not this function.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

#: Default long-poll wait, matching ``decide_watch.main``'s ``--wait``. Lives here
#: because :func:`config` is where it is applied; ``c2`` re-exports the name.
DEFAULT_WAIT_S = 20.0


def powershell_exe() -> str:
    import shutil

    return shutil.which("powershell") or "powershell.exe"


def ps_json(script: str, timeout: float = 60.0):
    """Run a PowerShell snippet, parse stdout as JSON: ``(rc, obj, raw)``."""
    try:
        proc = subprocess.run(
            [powershell_exe(), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, {}, f"{type(exc).__name__}: {exc}"
    raw = (proc.stdout or "").strip()
    if proc.returncode != 0:
        return proc.returncode, {}, (proc.stderr or raw).strip()
    try:
        return 0, json.loads(raw or "null"), raw
    except ValueError:
        return 1, {}, raw


def windowless_python() -> tuple[str, str]:
    """``pythonw.exe`` beside this interpreter, plus a note when it is missing."""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    if candidate.is_file():
        return str(candidate), ""
    return str(exe), "pythonw.exe 不在解释器旁边 ⇒ 注册的任务会带控制台窗口"


def probe_session(sid: str):
    """``(info, error)`` - an unreachable console is "unknown", not a crash."""
    from .. import api

    try:
        return api.session_info(sid), ""
    except Exception as exc:            # noqa: BLE001
        return {}, f"{type(exc).__name__}: {exc}"


def send_transport(sid: str, text: str, timeout: float = 60.0):
    from .. import direct

    return direct.send(sid, text)


def steer_transport(sid: str, text: str):
    """``direct.steer`` - the other half of #190's delivery choice.

    Present because the two channels **must be assembled at one point**: the
    notice leg refuses to start without it (``missing_injections``), and a
    fallback inside the leg would make "not assembled" read as "talk to
    production directly" (#190 QA P0-1).
    """
    from .. import direct

    return direct.steer(sid, text)


def _is_local(bus) -> bool:
    """Is ``bus`` the in-process daemon module (the legacy host), not a client?"""
    return getattr(bus, "__name__", "") == "super_agent.wss_bus"


def boot_id(bus=None, *, headless: bool = False) -> str:
    """The daemon's boot id through the **shared client** (S0).

    ``bus`` is the controller-injected client; ``None`` keeps the legacy meaning
    "the in-process daemon module" and only that. In headless mode there is no
    in-process daemon, so ``None`` refuses (:class:`~super_agent.bus_client.BusError`)
    instead of reporting ``""`` - an empty boot id makes every heartbeat look
    like a fresh daemon. An injected client that cannot answer also raises; only
    the legacy local module may answer ``""`` while it is not running.
    """
    from .. import bus_client

    resolved = bus if bus is not None else bus_client.resolve_bus(
        None, headless=headless, role="seams.boot_id")
    return bus_client.boot_id_of(
        resolved, role="seams.boot_id", local_empty=_is_local(resolved))


def thresholds(bus=None, *, headless: bool = False) -> dict:
    """The heartbeat registry through the shared client (S0). Never returns ``{}``.

    A dead daemon raises :class:`~super_agent.bus_client.BusError`; returning an
    empty table would make ``write_heartbeat`` a no-op for every name and silently
    switch the guardian checks off. ``None`` means the legacy in-process daemon
    module, and headless mode refuses that meaning.
    """
    from .. import bus_client

    resolved = bus if bus is not None else bus_client.resolve_bus(
        None, headless=headless, role="seams.thresholds")
    return bus_client.threshold_map(resolved, role="seams.thresholds")


def patrol_module(bus, *, dw=None, headless: bool = False):
    """The module whose guardian registry the patrol reads (#138 P0-1).

    Production's only launcher entry calls ``build_runner`` **without** ``bus``
    (``launcher.py``), so the leg is built with ``bus=None`` there. Asking that
    ``None`` for ``register_guardian`` skipped the repair silently, and
    ``/healthz.guardians`` never listed the missing heartbeat - which is the one
    half of the ruling that makes "warn and continue" acceptable.

    ``c2.config()`` already falls back to ``wss_bus`` when ``bus is None``, but the
    fallback only reached ``event_source``. Resolving it here keeps one answer for
    "which module owns the registry" instead of a second copy in the leg.

    Headless mode has no in-process registry to fall back to (S0): it refuses
    (:class:`~super_agent.bus_client.BusError`) rather than registering the
    heartbeat into a module nobody serves.
    """
    from .. import bus_client

    if bus is not None:
        return bus
    if headless:
        raise bus_client.BusError(
            "seams.patrol_module: headless 模式必须注入共享 bus，拒绝回落本地 wss_bus")
    if dw is None:
        from .. import decide_watch as dw
    source = getattr(dw._cfg(), "event_source", None)
    if source is not None:
        return source
    return bus_client.local_daemon()


def heartbeat(store_root: Path, *, bus=None, headless: bool = False,
              owner: str = ""):
    """A heartbeat writer bound to **this** state root on every beat.

    ``bus`` is threaded through to :func:`thresholds`/:func:`boot_id` so a
    headless project process reads the shared daemon's registry instead of a
    local module (S0). ``owner`` is the process's project key, which
    :func:`wss_heartbeat.bind` uses to refuse a second project overwriting the
    first one's binding inside one process.
    """
    from .. import wss_heartbeat

    def write(name: str, extra: dict | None = None) -> None:
        try:
            wss_heartbeat.bind(thresholds=lambda: thresholds(bus, headless=headless),
                               state_root=lambda: Path(store_root),
                               boot_id=lambda: boot_id(bus, headless=headless),
                               log=lambda _msg: None, owner=owner)
            wss_heartbeat.write_heartbeat(name, extra)
        except Exception:               # noqa: BLE001  a beat never kills a round
            return

    return write


def session_files(cfg: dict) -> tuple[dict, str]:
    """The three session-side files the C2 leg **reads**, plus why when it fell back.

    Returns ``(files, problem)``. ``problem`` is ``""`` when the session root
    resolved normally; otherwise it names the reason and ``files`` is empty.

    **Never raises** (ISS-139 P0-1). ``resolve_session_root`` raises
    ``SessionStreamNotConfigured`` when nothing declares a session stream, and
    that is a *configuration* answer, not a crash: ``c2.config()`` used to be
    pure assembly, and turning it into a call that can raise took the whole
    launcher down at build time (``build_runner`` -> ``register_c2`` ->
    ``host.py:62``), measured as two red tests in ``test_launcher_wss.py``. The
    caller decides what to do with the answer -- silence is not one of the
    options: ``register_c2`` writes the reason onto the health row.

    Why the root comes from :func:`session_events.resolve_session_root` and not
    from ``cfg["state_dir"]`` (ruling ``7207170455`` §3.1): that is the **same**
    function ``issue_cli`` and ``ctx_gate`` write through. Composing the path
    here would be a second resolution chain, and the symptom of a second chain
    is silence - the leg scans a file nobody writes and reports ``pending=0``
    forever. ``paths.state_dir`` and ``paths.engine_state_dir`` are deliberately
    allowed to differ (a test pins that), so "the engine root" is **not** the
    answer, and neither is ``state_dir`` on its own.

    **What goes where** - the two roots are not interchangeable:

    ``session_root`` (these files), written by the CLIs, read by the leg
        ``ledger.jsonl``          delivery rows to scan
        ``sessions.json``         ``sid`` per key, for ``resolve_recipients``
        ``issue_sessions.json``   worker name per thread, for ``_bind_name``

    ``state_root`` (``store.root``), the leg's **own** artifacts, never the CLIs'
        ``delivery_watch_state.json`` (scan offset), ``delivery_watch.log``,
        ``delivery_undelivered.log``, ``delivery_watch_stats.jsonl``,
        ``worker_liveness_state.json``, ``decide_watch.lock``, ``heartbeat/``.

    Reading those three from ``state_root`` is what broke #139: the leg found an
    empty ``ledger.jsonl`` that had never been written, and resolved no PM at all.
    """
    from .. import session_events

    try:
        root = session_events.resolve_session_root(cfg)
    except session_events.SessionStreamNotConfigured as exc:
        return {}, str(exc)
    return {
        "ledger": root / "ledger.jsonl",
        "sessions": root / "sessions.json",
        "bind": root / "issue_sessions.json",
    }, ""


def session_files_or_engine_root(cfg: dict, state_root: Path) -> dict:
    """The three session paths, degraded to ``state_root`` when nothing declares one.

    This is the fallback half of :func:`session_files`: it keeps ``c2.config()``
    from raising (ISS-139 P0-1) without hiding the fact, which travels through
    :func:`session_problem` onto the health row. ``state_root`` is the leg's own
    artifact root, so the degraded leg scans an empty ledger and resolves no PM -
    the pre-#139 behaviour, now reported instead of silent.
    """
    files, _problem = session_files(cfg)
    if files:
        return files
    return {"ledger": state_root / "ledger.jsonl",
            "sessions": state_root / "sessions.json",
            "bind": state_root / "issue_sessions.json"}


def session_problem(cfg: dict) -> str:
    """Why the three session paths degraded; ``""`` when they resolved normally.

    One question, one function: :func:`session_files` answers it, but
    ``c2.config()`` must not raise and cannot grow a fourth return value (every
    caller unpacks the triple). ``register_c2`` asks this and puts the answer on
    the health row - the same shape as ``heartbeat_problem`` (#138), where the
    leg stays healthy and the gap is still visible.
    """
    try:
        _files, problem = session_files(cfg)
    except Exception as exc:          # noqa: BLE001  never let the probe raise
        return f"{type(exc).__name__}: {exc}"
    return problem


def workspace_root(cfg: dict) -> Path:
    return Path(str(cfg.get("workspace_root") or os.getcwd())).resolve()


def config(cfg: dict, store, *, bus=None, port: int = 0,
           wait: float | None = None, headless: bool = False,
           owner: str = ""):
    """The complete ``DecideWatchConfig`` for this launcher. No guesswork.

    Assembled here rather than in ``c2`` (#138 rework): every injection this
    function supplies is a host seam, and ``c2`` is the consumer leg itself.

    Every injectable is supplied, because ``decide_watch.missing_injections()``
    refuses to start on a partial set and a launcher that half-wires the leg would
    register a component that can only fail - a permanent red row in every health
    summary. Returning the config keeps this testable without module state.

    The three session-side paths are passed **explicitly** (#139): omitting them
    let ``decide_watch._path()`` fall back to ``state_root``, which holds no
    session files. **Assembly never raises** (P0-1): an undeclared session root
    degrades through :func:`seams.session_files_or_engine_root`, and the reason
    reaches the health row via ``register_c2``.

    ``bus=None`` means the legacy in-process daemon module; ``headless=True``
    has no such module and refuses it (S0). The port resolves through
    :data:`bus_client.PORT` - the one place the literal lives.
    """
    from .. import bus_client
    from .. import decide_watch as dw

    room = cfg.get("engine") or {}
    resolved_bus = bus if bus is not None else bus_client.resolve_bus(
        None, headless=headless, role="seams.config")
    if owner:
        # Claimed here, not on the first beat: a fleet that hands two projects
        # to one heartbeat module is refused at assembly, where the caller can
        # see it, instead of inside a beat whose failure is swallowed.
        from .. import wss_heartbeat

        wss_heartbeat.claim(owner)

    state = Path(store.root)
    paths = session_files_or_engine_root(cfg, state)
    workspace = workspace_root(cfg)
    # 0 is not a port: an unconfigured local module and an uninjected client
    # both answer 0, so the documented default is the only usable answer.
    resolved_port = int(port or getattr(resolved_bus, "PORT", 0) or bus_client.PORT)
    waits = float(wait if wait is not None
                  else (room.get("decide_watch_wait_s") or DEFAULT_WAIT_S))

    def inject(path: str, body: dict, port_=0):
        return resolved_bus.bus_post(path, body, port=port_ or resolved_port)

    return dw.DecideWatchConfig(
        state_root=state,
        sessions_path=paths["sessions"],
        bind_path=paths["bind"],
        ledger_path=paths["ledger"],
        workspace_root=workspace,
        event_source=resolved_bus,
        heartbeat=heartbeat(state, bus=resolved_bus, headless=headless,
                            owner=owner),
        inject_event=inject,
        ps_json=ps_json,
        windowless_python=windowless_python,
        probe_session=probe_session,
        send_transport=send_transport,
        steer_transport=steer_transport,
        session_script=workspace / "tools" / "session_client.py",
        liveness_state_path=state / "worker_liveness_state.json",
        lock_path=state / "decide_watch.lock",
    ), waits, resolved_port
