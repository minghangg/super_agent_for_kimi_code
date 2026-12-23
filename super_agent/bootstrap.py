"""``python -m super_agent.bootstrap``: the first-real-run orchestrator (#P1-3).

Two stages, and only the first one lives here for now:

* ``check`` -- **read-only**. Answers "could a real full chain run here?", names
  every missing piece with a fix, and creates no Issue, session or file.
* ``run`` -- the explicit full-chain orchestration. It refuses to start until a
  person passes ``--confirm``, and it is deliberately **not** implemented by
  ``--mode observe`` or a fixture: those prove the engine boots, not that
  PM -> WK -> QA -> SR completed.

``init + observe`` is not the finish line (user ruling): a first run means a
throwaway Issue went through the real roles and closed. Until ``run`` exists,
this entry point says so plainly instead of quietly doing the smaller thing.

``check`` is the same implementation for a public newcomer and an existing LWA
deployment: it reads the resolved root and verifies, and it never rewrites a
value the deployment already chose.
"""
from __future__ import annotations

import argparse
import json
import sys

from pathlib import Path

from . import agent_config, bootstrap_check


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="super_agent.bootstrap",
        description="check a workbench before the first real full chain")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="read-only preflight; creates nothing")
    p_check.add_argument("--root", default=None,
                         help="workbench root for this command "
                              "(default: $SAFKC_WORKBENCH)")
    p_check.add_argument("--project", default=None,
                         help="project name to verify (allowlist key)")
    p_check.add_argument("--cwd", default=None,
                         help="that project's checkout (must be a git repo)")
    p_check.add_argument("--json", action="store_true",
                         help="machine-readable result")
    p_check.set_defaults(func=cmd_check)

    p_run = sub.add_parser(
        "run", help="the real one-shot PM->WK->QA->SR chain")
    p_run.add_argument("--confirm", action="store_true",
                       help="explicitly confirm creating a throwaway test Issue")
    p_run.add_argument("--repo", default="",
                       help="repository the test Issue is written to "
                            "(owner/name; required, no default)")
    p_run.add_argument("--root", default=None)
    p_run.add_argument("--project", default=None)
    p_run.add_argument("--cwd", default=None)
    p_run.add_argument("--state-dir", default="")
    p_run.add_argument("--session-cwd", default="")
    p_run.add_argument("--projects-file", default="")
    p_run.add_argument("--allowlist", default="")
    p_run.add_argument("--env-file", default="")
    p_run.add_argument("--launcher", action="store_true",
                       help="also start/health-check/stop the real launcher "
                            "(P1-3 requirement 6)")
    p_run.add_argument("--engine-config", default="",
                       help="engine.json for the launcher (default <root>/engine.json)")
    p_run.add_argument("--ui-port", type=int, default=None,
                       help="UI port the launcher must answer on (default: "
                            "workbench_ui.port, else 58733)")
    p_run.add_argument("--ready-s", type=float, default=60.0)
    p_run.add_argument("--stop-s", type=float, default=60.0,
                       help="seconds to wait for a graceful launcher stop "
                            "(default 60: the launcher's own shutdown budget is 30)")
    p_run.add_argument("--poll-s", type=float, default=10.0)
    p_run.add_argument("--deadline-s", type=float, default=900.0)
    p_run.add_argument("--json", action="store_true")
    p_run.set_defaults(func=cmd_run)
    return parser


def render(report: dict, *, as_json: bool = False) -> int:
    """One table, one exit code. ``0`` only when every check passed."""
    if as_json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        return 0 if report["ok"] else 1
    width = max((len(row["name"]) for row in report["checks"]), default=4)
    for row in report["checks"]:
        mark = "OK  " if row["ok"] else "FAIL"
        if row.get("level") == "warn":
            mark = "WARN"
        print(f"[{mark}] {row['name'].ljust(width)}  {row['detail']}")
        if (not row["ok"] or row.get("level") == "warn") and row["fix"]:
            print(f"         fix: {row['fix']}")
    failed = sum(1 for row in report["checks"] if not row["ok"])
    print(f"result: {'ok' if report['ok'] else f'{failed} 项缺'} "
          f"({len(report['checks'])} checks)")
    return 0 if report["ok"] else 1


def cmd_check(args) -> int:
    if getattr(args, "root", None):
        agent_config.set_root_override(args.root)
    report = bootstrap_check.run_checks(project=args.project, cwd=args.cwd)
    return render(report, as_json=bool(getattr(args, "json", False)))


def _write_guard(args) -> str:
    """Why ``run`` may not write, or ``""``. Both guards are required.

    ``--repo`` is never defaulted: a test Issue is written to the repository a
    person named, so a stray invocation cannot land in production. ``--confirm``
    is the second, separate acknowledgement.
    """
    if not str(getattr(args, "repo", "") or "").strip():
        return "--repo 必填：写测试 Issue 的仓（owner/name），没有默认值"
    if not getattr(args, "confirm", False):
        return "--confirm 必填：明确确认创建一个一次性测试 Issue"
    return ""


def _launcher_settings(args) -> dict:
    """``{config, allowlist, port, ready_s, stop_s}`` for the launcher stage.

    The defaults come from the resolved root, and the port from the engine
    config's ``workbench_ui.port`` when the caller did not name one. Nothing is
    invented: a port that cannot be read is ``None``, which the stage treats as
    "check health only".
    """
    root = agent_config.root()[0] if _root_or_none() else None
    config = str(getattr(args, "engine_config", "") or "")
    if not config and root is not None:
        config = str(Path(root) / "engine.json")
    allowlist = str(getattr(args, "allowlist", "") or "")
    if not allowlist and root is not None:
        allowlist = str(Path(root) / "allowlist.json")
    port = getattr(args, "ui_port", None)
    if port is None and config and Path(config).is_file():
        port = _port_from_config(config)
    return {"config": config, "allowlist": allowlist, "port": port,
            "ready_s": float(getattr(args, "ready_s", 60.0) or 60.0),
            "stop_s": float(getattr(args, "stop_s", 60.0) or 60.0)}


def _root_or_none():
    try:
        return agent_config.root()[0]
    except agent_config.WorkbenchRootMissing:
        return None


def _port_from_config(config: str):
    """``workbench_ui.port`` from one engine config, or ``None``."""
    try:
        doc = json.loads(Path(config).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    section = doc.get("workbench_ui") if isinstance(doc, dict) else None
    raw = (section or {}).get("port") if isinstance(section, dict) else None
    try:
        return int(raw) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None


def render_run(report: dict, *, as_json: bool = False) -> int:
    if as_json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        return 0 if report["ok"] else 1
    print(f"bootstrap run: {'ok' if report['ok'] else 'FAILED at ' + report['step']}"
          f"  repo={report['repo']} issue={report['issue']} marker={report['marker']}")
    if report["error"]:
        print(f"  error: {report['error']}")
    print(f"  created: {len(report['created'])} "
          + ", ".join(f"{c['kind']}={c['ref']}" for c in report["created"]))
    cleaned_ok = sum(1 for c in report["cleaned"] if c["ok"])
    print(f"  cleaned: {cleaned_ok}/{len(report['cleaned'])}"
          + ("" if cleaned_ok == len(report["cleaned"]) else "  ← 有残留"))
    for row in report["cleaned"]:
        if not row["ok"]:
            print(f"    LEFT {row['kind']}={row['ref']}: {row['detail']}")
    launcher = report.get("launcher") or {}
    if launcher:
        print(f"  launcher: started={launcher.get('started')} "
              f"healthy={launcher.get('healthy')} "
              f"stopped={launcher.get('stopped')} pid={launcher.get('pid')}")
    residue = report.get("residue") or {}
    if residue:
        left = residue.get("residue") or []
        print(f"  residue: {'none' if not left else '; '.join(left)}")
    return 0 if report["ok"] else 1


def cmd_run(args) -> int:
    """The real one-shot PM->WK->QA->SR chain, behind two explicit guards."""
    from . import bootstrap_port, bootstrap_run

    refusal = _write_guard(args)
    if refusal:
        print(f"bootstrap run: {refusal}", file=sys.stderr)
        return 2
    if getattr(args, "root", None):
        agent_config.set_root_override(args.root)
    preflight = bootstrap_check.run_checks(project=args.project, cwd=args.cwd)
    if not preflight["ok"]:
        render(preflight)
        print("bootstrap run: check 未通过，未创建任何 Issue／会话", file=sys.stderr)
        return 1
    port = bootstrap_port.RealPort(
        projects_file=str(getattr(args, "projects_file", "") or ""),
        allowlist=str(getattr(args, "allowlist", "") or ""),
        env_file=str(getattr(args, "env_file", "") or ""))
    launcher = {}
    if getattr(args, "launcher", False):
        launcher = _launcher_settings(args)
    chain = bootstrap_run.Chain(
        port, project=args.project, repo=args.repo, cwd=args.cwd,
        state_dir=str(getattr(args, "state_dir", "") or ""),
        session_cwd=str(getattr(args, "session_cwd", "") or ""),
        poll_s=float(getattr(args, "poll_s", 10.0) or 10.0),
        deadline_s=float(getattr(args, "deadline_s", 900.0) or 900.0),
        launcher=launcher)
    return render_run(chain.run(), as_json=bool(getattr(args, "json", False)))


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except agent_config.ConfigError as exc:
        print(f"bootstrap: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
