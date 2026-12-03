"""``python -m super_agent.workbench_ui`` — the local read-only page (#81 里程碑 3).

Why this module exists
----------------------
The service (:mod:`super_agent.workbench_ui_serve`) and the view
(:mod:`super_agent.workbench_ui_view`) are library-shaped; this is the only place
that knows how the process starts. It exists separately because everything else
must be importable and testable without binding a port.

It **is** a resident capability now (#156): the launcher starts it as one of its
legs, on a fixed configurable port, and stops it with the engine. The old M3
裁决 (cid 7248269554, "started by hand, never resident") was replaced by the user
on 2026-11-29 —「工作台页面服务，默认常驻，可以选择关闭」. This module stays the
manual entry point; both paths share ``make_server``, and this one still refuses
a fixed port because a person at the terminal reads the URL it prints.

Root resolution follows the one chain in :mod:`super_agent.workbench_root`: an
explicit ``--root``, then ``$SAFKC_WORKBENCH``, then the evidence-only reverse
inference. Nothing here falls back to the working directory or this checkout, and
a root that cannot be resolved exits non-zero with the reason — a page showing a
guessed deployment is worse than no page.
"""
from __future__ import annotations

import argparse
import sys

from . import workbench_ui_projects as projects_mod
from . import workbench_ui_serve as serve_mod
from . import workbench_ui_view as view_mod


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m super_agent.workbench_ui")
    parser.add_argument("--root", default="",
                        help="工作台根（默认 $SAFKC_WORKBENCH，再退到 events.jsonl 反推）")
    parser.add_argument("--port", type=int, default=serve_mod.PORT,
                        help="端口固定为 0：由系统分配空闲端口（裁决 M3 判据 2）")
    parser.add_argument("--host", default=serve_mod.HOST,
                        help="监听地址（只允许 127.0.0.1）")
    parser.add_argument("--once", action="store_true",
                        help="只渲染一次总览文本，不监听端口（自检用）")
    args = parser.parse_args(argv)
    # 裁决 M3 判据 2 原文「端口不可固定」。The check is explicit rather than
    # ``choices=[0]`` because argparse's own message ("invalid choice: 18099")
    # never says *why* the value is refused, and the reason is the criterion.
    if args.port != serve_mod.PORT:
        print(f"workbench_ui: 端口不可固定，--port 只接受 {serve_mod.PORT}"
              f"（由系统分配空闲端口）；实际 {args.port}", file=sys.stderr)
        return 2
    if args.host not in serve_mod.LOOPBACK_HOSTS:
        print(f"workbench_ui: 只允许 loopback，实际 --host {args.host}", file=sys.stderr)
        return 2
    root = args.root.strip() or None
    if args.once:
        out = view_mod.overview(view_mod.inspect(root))
        if not out.get("ok"):
            for line in out.get("errors") or ["读取失败"]:
                print(f"workbench_ui: {line}", file=sys.stderr)
            return 2
        print(f"workbench_ui: root={out['root']} source={out['root_source']} "
              f"engine={out['engine'].get('verdict')} "
              f"projects={len(out['projects'].get('rows') or [])} "
              f"backups={out['backups']['total']}")
        summary = projects_mod.projects(view_mod.inspect(root))
        ledger = summary.get("ledger") or {}
        print(f"workbench_ui: assignments="
              f"{ledger.get('total') if ledger.get('ok') else '未知'}"
              f"（{ledger.get('path') or '无台账'}）"
              f" 在飞={sum(row['in_flight'] or 0 for row in summary.get('projects') or [])}",
              flush=True)
        for warn in out.get("warnings") or []:
            print(f"WARN {warn}", file=sys.stderr)
        return 0
    # Fail here, before the port is opened: an unresolvable root is a refusal,
    # and a listening page that cannot read the deployment is a trap.
    probe = view_mod.inspect(root)
    if not probe.get("ok"):
        for line in probe.get("errors") or ["工作台根未解析"]:
            print(f"workbench_ui: {line}", file=sys.stderr)
        return 2
    try:
        server, token = serve_mod.make_server(
            host=args.host, port=args.port, config=(probe["evidence"]["root"], ""),
            inspect=lambda: view_mod.inspect(root),
            transport=_transport(probe["evidence"]["root"]))
    except OSError as exc:
        print(f"workbench_ui: 无法绑定 {args.host}:{args.port} - {exc}", file=sys.stderr)
        return 1
    return serve_mod.serve(server, token)


def _transport(root=None):
    """The send callable this deployment allows, or ``None`` (#181).

    **Read from the deployment's own document, not from the default table.**
    ``config.load(None, {})`` answers ``DEFAULTS`` and never opens a file, so the
    previous form of this function returned ``None`` for every deployment — the
    QA P1-A. The rule is
    :func:`super_agent.launcher_parts.workbench_config_root.send_transport`, the
    same one the resident leg uses; that function answers from the runtime
    directory and never from the login root, so a second deployment's ``at_send``
    cannot authorise this one (QA P1-B).

    ``root`` is the workbench root this process serves; omitted, it resolves the
    same way ``main`` resolves it — ``$SAFKC_WORKBENCH``, then the evidence-only
    inference — so a caller asking "what would this process do" gets that answer.
    """
    from pathlib import Path

    from . import workbench_root
    from .launcher_parts.workbench_config_root import send_transport

    if root is None:
        root = workbench_root.resolve_root()[0]
    return send_transport(root=Path(root))


if __name__ == "__main__":
    raise SystemExit(main())
