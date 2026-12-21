"""``python -m super_agent.fleet_cli``: the fleet's operator surface (P5-2).

Commands, and nothing beyond them::

    fleet status  [--control-root R] [--specs S]
    fleet start   [--control-root R] [--specs S] [--project KEY ...]
    fleet stop    [--control-root R] [--specs S] [--project KEY ...] [--wait-s N]
    fleet restart [...]                       # stop then start, one project or all
    fleet export  [...]                       # the read-only JSON summary

Exit codes say which thing refused, so a caller never has to parse prose::

    0  success
    2  bad input (unknown project, unreadable spec table, bad option)
    3  another controller owns the control root
    4  at least one project refused or did not stop
    5  a project process could not be started

Layout: one control root holds ``projects/<key>/runtime`` per project. The spec
table is a JSON object ``{key: ProjectSpec.to_manifest() | allowlist entry}`` -
either shape is accepted, because the allowlist file and a manifest answer the
same questions and asking an operator to convert one into the other would be a
second format to keep in sync.

What this module does **not** do: it never touches ``autostart``. The OS
registers the controller only (one entry, never one per project); wiring that
entry is a later card, and a project process has no autostart of its own by
design.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from . import fleet_aggregate, fleet_controller, fleet_lease, project_spec
from .project_spec import ProjectSpec, ProjectSpecError

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_CONTROLLER_BUSY = 3
EXIT_PROJECT_REFUSED = 4
EXIT_START_FAILED = 5

#: Where a control root lives when ``--control-root`` is omitted: beside the
#: runtime tree this package already uses, never the process cwd.
DEFAULT_CONTROL_NAME = "fleet"


class SpecTableError(ValueError):
    """The spec table cannot be turned into specs; the message says which entry."""


def load_specs(path) -> dict:
    """``{key: ProjectSpec}`` from a spec table; every entry is validated."""
    raw = Path(path).read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise SpecTableError("spec 表必须是 {key: spec} 对象")
    specs = {}
    for key, entry in data.items():
        specs[str(key)] = _spec_of(str(key), entry)
    if not specs:
        raise SpecTableError("spec 表为空：没有项目可管")
    return specs


def _spec_of(key: str, entry) -> ProjectSpec:
    """One entry as a spec: the manifest shape, else the allowlist entry shape."""
    if not isinstance(entry, dict):
        raise SpecTableError(f"项目 {key!r} 必须是对象")
    # The allowlist entry shape is recognisable by its own policy fields; a
    # manifest carries none of them. Detecting by "key absent" is not enough:
    # an allowlist entry also has cwd/repo, and feeding it to the manifest
    # reader would report every policy field as an unknown key.
    allowlist_only = {"mode", "creation_mode", "issues", "actions", "roles"}
    if allowlist_only & set(entry):
        return project_spec.spec_from_entry(key, entry)
    from .project_process import spec_from_manifest

    return spec_from_manifest({"key": key, **entry})


def _load_base(path) -> dict:
    """The deployment layer, merged over the public defaults like ``--config``.

    ``build_child_config`` copies its ``base`` over nothing: a raw partial JSON
    would replace the defaults and fail validation on the first missing key.
    Loading through :func:`super_agent.config.load` keeps the file in the same
    overrides shape the launcher itself consumes.
    """
    from . import config as config_mod

    try:
        return config_mod.load(str(Path(path)), None)
    except config_mod.ConfigError as exc:
        raise SpecTableError(f"--base 不是合法引擎配置：{exc}") from None


def _controller(args, *, generation: str | None = None) -> fleet_controller.FleetController:
    specs = load_specs(args.specs)
    root = Path(args.control_root or Path(args.specs).parent / DEFAULT_CONTROL_NAME)
    if args.project:
        missing = [key for key in args.project if key not in specs]
        if missing:
            raise ValueError(f"未知项目 {missing}：表里有 {sorted(specs)}")
        specs = {key: specs[key] for key in args.project}
    base = _load_base(args.base) if getattr(args, "base", None) else None
    return fleet_controller.FleetController(root, specs, generation=generation,
                                            base=base)


def status_report(controller) -> dict:
    """The read-only aggregate. ``ready`` means every project is adopt-able.

    A refusal, an expired lease or an unmanaged process keeps it false, so "all
    green" can never be reported while one project still needs a decision.
    """
    rows = {}
    for key in sorted(controller.specs):
        info = controller.assess(key)
        lease = info["lease"] or {}
        rows[key] = {"state": info["state"], "pid": info.get("pid"),
                     "reason": info["reason"],
                     "generation": lease.get("generation", ""),
                     "lease_ts": lease.get("ts"),
                     "detached": bool(lease.get("detached")),
                     "runtime_root": str(controller.runtime_root(key))}
    counts: dict[str, int] = {}
    for row in rows.values():
        counts[row["state"]] = counts.get(row["state"], 0) + 1
    ready = bool(rows) and all(row["state"] == "adoptable" for row in rows.values())
    return {"generation": controller.generation, "ready": ready,
            "projects": rows, "counts": counts}


def aggregate_report(controller, *, now: float | None = None) -> dict:
    """Status + lease + per-project work counts, read-only (S4).

    Built on :func:`super_agent.fleet_aggregate.project_row` so the two status
    surfaces publish one shape: the aggregate adds the four work counters
    (active/blocked/needs SR/outbox) to the lease row the fleet already knows.
    """
    report = status_report(controller)
    stamp = time.time() if now is None else float(now)
    for key, row in report["projects"].items():
        detail = fleet_aggregate.project_row(controller.specs[key],
                                             controller.runtime_root(key), now=stamp)
        for name in ("flow", "source_provider", "health_state", "last_loop_at",
                     "last_loop_age_s", "last_error", "active_assignments",
                     "blocked_assignments", "needs_person", "needs_sr",
                     "outbox_unfinished", "outbox_waiting_person",
                     "outbox_uncertain", "read_problems"):
            if name in detail:
                row[name] = detail[name]
        # The aggregate's own state is the work state (healthy/degraded/
        # unknown/...); the lease state stays visible beside it, so "the process
        # is adoptable but the index is unreadable" reads as both facts.
        row["work_state"] = detail["state"]
        row["work_reason"] = detail["reason"]
        row["repo"] = detail["repo"]
        row["flow"] = detail["flow"]
    report["needs_sr_total"] = fleet_aggregate.aggregate(
        controller.specs, control_root=controller.control_root, now=stamp
    )["needs_sr_total"]
    return report


def stop_all(controller, *, wait_s: float) -> dict:
    """Stop every project: a refusal is a row naming the reason, never a crash."""
    rows = {}
    for key in sorted(controller.specs):
        try:
            rows[key] = controller.stop(key, wait_s=wait_s)
        except fleet_controller.FleetError as exc:
            rows[key] = {"key": key, "status": "refused", "stopped": False,
                         "reason": exc.reason}
    return {"projects": rows}


def _print(payload) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=1, sort_keys=True))


# ------------------------------------------------------------------- commands
def cmd_status(args) -> int:
    controller = _controller(args)
    report = aggregate_report(controller)
    if args.table:
        print(fleet_aggregate.render_table(_table_view(report)))
    else:
        _print(report)
    return EXIT_OK if report["ready"] else EXIT_PROJECT_REFUSED


def _table_view(report: dict) -> dict:
    """``render_table``'s input: work state when readable, lease state beside it.

    The ``WHY`` column follows the state it belongs to - a row that is
    ``healthy`` must not print the lease's "nothing here" sentence.
    """
    rows = {}
    counts: dict[str, int] = {}
    for key, row in report["projects"].items():
        work = row.get("work_state")
        shown = work or row["state"]
        counts[shown] = counts.get(shown, 0) + 1
        rows[key] = {**row, "state": shown, "lease_state": row["state"],
                     "reason": row.get("work_reason") if work else row.get("reason")}
    return {**report, "projects": rows, "counts": counts}


def cmd_start(args) -> int:
    controller = _controller(args)
    report = controller.start_all()
    _print(report)
    for row in report["projects"].values():
        if row.get("action") == "refuse":
            return EXIT_PROJECT_REFUSED
    return EXIT_OK


def cmd_stop(args) -> int:
    controller = _controller(args)
    report = stop_all(controller, wait_s=float(args.wait_s))
    _print(report)
    failed = [key for key, row in report["projects"].items()
              if not row.get("stopped")]
    return EXIT_OK if not failed else EXIT_PROJECT_REFUSED


def cmd_restart(args) -> int:
    controller = _controller(args)
    stopped = stop_all(controller, wait_s=float(args.wait_s))
    _print({"stopped": stopped})
    failed = [key for key, row in stopped["projects"].items()
              if not row.get("stopped")]
    if failed:
        return EXIT_PROJECT_REFUSED
    started = controller.start_all()
    _print({"started": started})
    for row in started["projects"].values():
        if row.get("action") == "refuse":
            return EXIT_PROJECT_REFUSED
    return EXIT_OK


def cmd_export(args) -> int:
    """Read-only: status plus each project's lease record and paths.

    No engine state is copied - index, outbox, cursor and ledger stay in the
    project runtime root. This is what a controller restart (and a later
    aggregate read) consumes, so it must never become a second source.
    """
    controller = _controller(args)
    report = status_report(controller)
    for key, row in report["projects"].items():
        root = controller.runtime_root(key)
        row["lease"] = fleet_lease.read(root)
        row["engine_pid"] = fleet_lease.read_engine_pid(root)
    _print(report)
    return EXIT_OK


def cmd_serve(args) -> int:
    """The resident controller entry the login autostart registers."""
    import threading

    from . import fleet_serve, stopcontrol

    controller = _controller(args)
    log = lambda row: _serve_log(controller, row)
    stop = threading.Event()
    previous = stopcontrol.install_stop_handlers(stop)
    try:
        return fleet_serve.serve(controller, stop_event=stop, log=log)
    finally:
        stopcontrol.restore_handlers(previous)


def _serve_log(controller, row: dict) -> None:
    """Event rows beside the controller lock; the control root always exists."""
    import json

    try:
        path = Path(controller.control_root) / "fleet_serve.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False, sort_keys=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def cmd_install_autostart(args) -> int:
    from . import fleet_autostart

    return fleet_autostart.install(args.specs, args.control_root or
                                   Path(args.specs).parent / DEFAULT_CONTROL_NAME,
                                   backend=args.backend or "",
                                   dry_run=bool(args.dry_run))


def cmd_remove_autostart(args) -> int:
    from . import fleet_autostart

    return fleet_autostart.remove(backend=args.backend or "",
                                  dry_run=bool(args.dry_run))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="super_agent.fleet_cli",
                                 description="FleetController control surface")
    ap.add_argument("--control-root", default=None,
                    help="root holding projects/<key>/runtime "
                         "(default: <specs dir>/fleet)")
    ap.add_argument("--specs", required=True,
                    help="JSON file: {key: ProjectSpec manifest | allowlist entry}")
    ap.add_argument("--project", action="append", default=None,
                    help="limit to this project key (repeatable)")
    ap.add_argument("--base", default=None,
                    help="部署层引擎配置 JSON（--config 同形：私有段如 "
                         "engine.supervisor_sid、github.poll_interval_s 随它"
                         "带进每个子进程）；缺省只用公开默认")
    sub = ap.add_subparsers(dest="command", required=True)
    status = sub.add_parser("status", help="read-only state of every project")
    status.add_argument("--table", action="store_true",
                        help="one line per project instead of JSON")
    sub.add_parser("start", help="adopt healthy processes, start the rest")
    stop = sub.add_parser("stop", help="revoke lease, grace, budget, own tree")
    stop.add_argument("--wait-s", type=float, default=fleet_controller.DEFAULT_STOP_S,
                      help="per-project stop budget in seconds")
    restart = sub.add_parser("restart", help="stop then start")
    restart.add_argument("--wait-s", type=float, default=fleet_controller.DEFAULT_STOP_S)
    sub.add_parser("export", help="status + lease records, read-only")
    sub.add_parser("serve", help="resident controller: lock, adopt/start, renew")
    for name, help_text in (
            ("install-autostart",
             "register the one controller login entry (refuses a legacy entry)"),
            ("remove-autostart", "remove the controller login entry only")):
        cmd = sub.add_parser(name, help=help_text)
        cmd.add_argument("--backend", default="",
                         help="startup/scheduled (Windows), systemd/cron (POSIX); "
                              "default: this host's choice")
        cmd.add_argument("--dry-run", action="store_true",
                         help="print what would change; touch nothing")
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    handler = {"status": cmd_status, "start": cmd_start, "stop": cmd_stop,
               "restart": cmd_restart, "export": cmd_export,
               "serve": cmd_serve,
               "install-autostart": cmd_install_autostart,
               "remove-autostart": cmd_remove_autostart}[args.command]
    try:
        return handler(args)
    except FileNotFoundError as exc:
        print(f"fleet: spec 表读不出：{exc}", file=sys.stderr)
        return EXIT_INPUT
    except (ValueError, ProjectSpecError) as exc:
        print(f"fleet: {exc}", file=sys.stderr)
        return EXIT_INPUT
    except fleet_controller.FleetError as exc:
        print(f"fleet: {exc}", file=sys.stderr)
        return {"busy": EXIT_CONTROLLER_BUSY,
                "start": EXIT_START_FAILED}.get(exc.kind, EXIT_PROJECT_REFUSED)


if __name__ == "__main__":
    raise SystemExit(main())
