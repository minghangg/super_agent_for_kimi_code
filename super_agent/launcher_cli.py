"""The launcher's command line, split out so ``launcher.py`` stays a host.

Why a separate module: the flag surface is a contract (``cli``'s own options,
mirrored) and the rest of ``launcher.py`` is behaviour. Keeping them in one file
made the host cross the 300-line line the moment a new flag was added, and the
added lines would then sit next to the stop logic - exactly the "one more thing
in the big file" that ``worker.md`` §3.1 stops.

The flags are the ones ``cli._build`` reads. They are declared here rather than
``import``ed from ``cli`` because ``cli`` has one parser for every subcommand,
and reusing that one would register ``status``/``doctor``/``run`` a second time.
"""
from __future__ import annotations

import argparse


class Args:
    """The flags ``cli._build`` reads, so the config chain is reused verbatim.

    Reusing that function rather than re-reading the config here is deliberate:
    a second resolution order is how ``--state-dir`` starts meaning two things,
    and ``legacy_state_dir`` / ``choose_root`` would be skipped silently.
    """

    def __init__(self, *, config=None, state_dir=None, mode=None, role=None,
                 source=None, allowlist=None, session_api=None,
                 accept_empty_index=False, allow_empty_cursor=False):
        self.config = config
        self.state_dir = state_dir
        self.mode = mode
        self.role = role
        self.source = source
        self.allowlist = allowlist
        self.session_api = session_api
        self.accept_empty_index = accept_empty_index
        self.allow_empty_cursor = allow_empty_cursor


MODES = ("observe", "assist")
SOURCES = ("none", "fixture", "live")
SESSION_APIS = ("real", "none")

#: Same vocabulary the legs accept as "off" (``readapi.enabled``,
#: ``workbench_ui.enabled``, ``engine.at_service``). Kept here rather than
#: imported so parsing stays free of the leg modules; the legs remain the
#: authority for what they do with their own key.
OFF_VALUES = ("off", "none", "0", "false")

#: The legs a headless project process must not run (P5 S1). Each one either
#: binds a socket (``wss``/``at``/``readapi``/``workbench_ui``) or only makes
#: sense beside such a listener (``reporter`` renders a page for it). Engine and
#: C2 stay: without them the process would be a shell, which the card refuses.
HEADLESS_FORBIDDEN_LEGS = ("wss", "at", "reporter", "readapi", "workbench_ui")


def _enabled(value) -> bool:
    """``"on"`` unless the value is one of :data:`OFF_VALUES`."""
    return str(value if value is not None else "on").strip().lower() not in OFF_VALUES


def headless_refusals(cfg: dict, *, force_wss: bool = False) -> list[str]:
    """Every project-port request a headless process cannot honour (P5 S1).

    A headless project process is a **client** of the shared daemon and runs
    Engine＋C2 only. Any configuration that asks for a listener of its own is
    refused here, naming the key - being silently ignored is the failure mode
    this exists to prevent (the leg would simply vanish from the process).

    Distinctions that matter:

    * ``readapi`` / ``workbench_ui`` are **undeclared by default**, so their
      presence is itself a request; a present section that is not switched off
      is refused.
    * ``engine.at_service`` defaults to ``on``, so "declared a different
      ``at_question_port``" is the explicit signal that a listener was meant.
      With the default port and the default switch there is nothing to refuse.
    * ``--wss`` asks for the daemon itself; in headless that would be a second
      daemon, refused by name.
    * ``bus.port`` is **not** a refusal: connecting to the shared daemon is
      exactly what a headless client must do.
    """
    from .config_defaults import DEFAULTS

    out: list[str] = []
    if force_wss:
        out.append("--wss：headless 进程是共享 daemon 的 client，禁止自己起 WSS daemon")
    engine_cfg = cfg.get("engine") or {}
    default_at = int(DEFAULTS["engine"]["at_question_port"])
    at_port = engine_cfg.get("at_question_port")
    if _enabled(engine_cfg.get("at_service")) and at_port not in (None, "", default_at):
        out.append(f"engine.at_question_port={at_port}：headless 不绑定 AT 端口")
    for section in ("readapi", "workbench_ui"):
        value = cfg.get(section)
        if value is None:
            continue
        if not isinstance(value, dict):
            out.append(f"{section}：应为对象，headless 无法确认无端口请求")
            continue
        if _enabled(value.get("enabled")):
            port = value.get("port")
            where = f"{section}.port={port}" if port not in (None, "") else section
            out.append(f"{where}：headless 不绑定 {section} 端口")
    return out


def headless_problems(cfg: dict, *, force_wss: bool) -> list[str]:
    """Print and return the port refusals; an empty list means "start it"."""
    import sys

    problems = headless_refusals(cfg, force_wss=force_wss)
    for problem in problems:
        print(f"headless 拒绝：{problem}", file=sys.stderr)
    if problems:
        print("headless 模式只跑 Engine＋C2；去掉上面的端口配置或不要用 --headless",
              file=sys.stderr)
    return problems


def headless_live_legs(rn) -> list[str]:
    """Print and return any listening leg a headless runner still enabled."""
    import sys

    live = headless_binds(rn)
    if live:
        print(f"headless 装配失败：这些腿仍启用 {', '.join(live)}", file=sys.stderr)
    return live


def headless_binds(rn) -> list[str]:
    """The listening legs of ``rn`` that are still enabled - empty is the criterion.

    Asked of the **assembled runner**, not of the arguments: a leg switched on by
    one forgotten ``enable_*`` is exactly what the whitelist must catch.
    """
    return [name for name in HEADLESS_FORBIDDEN_LEGS
            if rn.component(name).enabled]


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="super_agent.launcher",
                                 description="Single-process host for A/B/C")
    ap.add_argument("--config", default=None)
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--mode", default=None, choices=list(MODES))
    ap.add_argument("--role", default=None)
    ap.add_argument("--source", default=None, choices=list(SOURCES))
    ap.add_argument("--allowlist", default=None)
    ap.add_argument("--session-api", default=None, choices=list(SESSION_APIS))
    ap.add_argument("--accept-empty-index", action="store_true")
    ap.add_argument("--allow-empty-cursor", action="store_true")
    sub = ap.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run every component on one loop")
    run.add_argument("--wss", dest="wss", action="store_true", default=None,
                     help="force the WSS component on (default: on when injected)")
    run.add_argument("--no-wss", dest="wss", action="store_false",
                     help="force the WSS component off")
    run.add_argument("--supervisor", default=None,
                     help="rescue override for the recipient sid (default: the "
                          "config chain, i.e. engine.supervisor_sid -> "
                          "sessions.json); it reaches the supervisor probe, the "
                          "delivery and the liveness patrol")
    run.add_argument("--headless", action="store_true",
                     help="project-process mode (P5 S1): Engine + C2 only, all "
                          "in-process listeners off, the bus is the shared "
                          "daemon this process connects to; a config that asks "
                          "for a port of its own is refused, not ignored")
    run.add_argument("--project", default="",
                     help="project key this process serves; it names the "
                          "heartbeat binding so a second project cannot rebind "
                          "it (headless only)")
    sub.add_parser("status", help="print the lock and the engine health snapshot")
    stop = sub.add_parser("stop", help="stop the recorded launcher gracefully")
    stop.add_argument("--wait-s", dest="wait_s", type=float, default=60.0,
                      help="seconds to wait for the pid to exit (default 60); "
                           "never escalates to a hard kill")
    return ap
