"""``migration export|restore``: one command each way (P2-3).

P2-1 writes a package and P2-2 answers what importing it would change; neither is
a command an operator can run. This module is the single entry that ties them
together, so there is **one** order rather than two callers who each remember
most of it::

    verify -> preview -> show changes/conflicts/window -> refuse a live engine
    -> back up the target -> stage -> reconcile hashes -> move in
    -> clear the marker -> postcheck -> print the start command

Every step is delegated: the exporter is :mod:`super_agent.deployment_export`,
the preview (which itself verifies first) is
:mod:`super_agent.deployment_preview`, and the write phase -- backup, stage,
reconcile, move in, rollback, postcheck -- is
:mod:`super_agent.migration_restore`. Nothing here re-implements selection,
binding or manifest logic.

Four things this command will not do: **skip the preview** (``--yes`` confirms,
it does not replace the answer being confirmed; ``--dry-run`` stops after the
preview and writes nothing); **restart anything** (the start command is printed,
not run); **delete the source** (the package is a copy); or **print a
credential** (only ``auth_files`` and a boolean are reported).

A refusal leaves the target's bytes unchanged: a bad package, a conflict or an
unbound ``cwd`` is refused by the preview before the target is read for writing,
and a failure *after* the backup is rolled back by deleting exactly the paths
this run created; files that were already there are never touched.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from . import deployment_export, deployment_preview, workbench_maintenance
from . import migration_restore as write_phase
from . import workbench_migration_commit as commit
from .workbench_backup_create import live_engine
from .workbench_result import result

#: Re-exported so the renderers and the tests keep one import face.
ERROR_CAP = write_phase.ERROR_CAP
MARKER_REL = write_phase.MARKER_REL
STAGE_PREFIX = write_phase.STAGE_PREFIX


def export(root, *, out=None, include_auth: bool = False, mode: str = "full",
           history_days=None, artifact_days=None) -> dict:
    """Take a migration package of ``root``; the exporter does the work.

    ``mode`` must be ``full``. A migration package that quietly held only the
    control plane would restore a workbench with no runtime, so ``config_only``
    is **refused here** rather than downgraded silently -- the exporter's own
    live-engine refusal is the correct answer, and a caller that asked for the
    control plane alone should run ``backup`` instead.

    ``history_days``/``artifact_days`` are passed through when given, so the
    package records the window the operator asked for instead of the defaults.
    """
    if str(mode or "").strip() != "full":
        return result("migration_export", ok=False, code="bad_mode",
                      errors=[f"export 只支持 --mode full（迁移需要运行态）；"
                              f"实际 {mode!r}。只要控制面请用 backup --backup-mode "
                              f"config_only"])
    window: dict = {}
    for name, value in (("history_days", history_days),
                        ("artifact_days", artifact_days)):
        if value is None:
            continue
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            return result("migration_export", ok=False, code="bad_window",
                          errors=[f"--{name.replace('_', '-')} 必须是非负整数，"
                                  f"实际 {value!r}"])
        window[name] = value
    return deployment_export.export(
        root, out=out, mode="full", include_auth=include_auth, **window)


def restore(package, target, *, dry_run: bool = False, yes: bool = False,
            remaps=None, session_root: str = "") -> dict:
    """Import ``package`` into ``target``, in the one order the docstring states.

    ``dry_run`` stops after the preview; ``yes`` is required to write and never
    skips the preview. ``remaps`` (``{dotted leaf: new directory}``) and
    ``session_root`` are handed to **both** the preview and the write phase, so
    the answer that is confirmed is the answer that is written. The returned
    ``evidence`` is what the CLI prints, and it carries counts, the window, the
    conflicts and the rewritten values -- never the ``auth`` body.
    """
    preview = deployment_preview.preview(package, target, remaps=remaps,
                                         session_root=session_root)
    shown = _shown(preview)
    if not preview["ok"]:
        return _refused("preview_refused", preview, shown)
    if dry_run:
        return result("migration_restore", code="dry_run", evidence=shown,
                      warnings=["--dry-run：只 preview，未写入任何文件"])
    holder = live_engine(Path(target))
    if holder:
        return _refused("engine_live", preview, shown, errors=[
            f"目标根有引擎在跑（pid={holder['pid']}）：先停引擎再 restore"])
    problem = workbench_maintenance.target_problem(target)
    if problem:
        return _refused("target_unusable", preview, shown, errors=[problem])
    if not yes:
        return _refused("confirmation_required", preview, shown, errors=[
            "restore 会改写目标根：看上面预览后加 --yes 确认"])
    try:
        with workbench_maintenance.target_locks(
                target, job_id=str(shown.get("package_hash") or ""),
                purpose="migration") as normalized:
            return write_phase.import_package(
                Path(package), normalized, shown, remaps=remaps,
                session_root=session_root, move_in=commit.move_in,
                reconcile=_reconcile)
    except ValueError as exc:
        return _refused("target_unusable", preview, shown, errors=[str(exc)])
    except workbench_maintenance.LockBusy as exc:
        return _refused("maintenance_busy", preview, shown, errors=[str(exc)])


def _reconcile(stage: Path, manifest: dict, plan: dict) -> None:
    """Forwarder to the write phase's hash check.

    A named seam on purpose: the reconcile is the step whose failure must be
    simulated (and rolled back) in a test, and patching a module attribute is the
    only way to do that without a real disk fault.
    """
    write_phase._reconcile(stage, manifest, plan)


def _shown(preview: dict) -> dict:
    """The part of a preview the operator reads, and a restore result reuses."""
    ev = preview.get("evidence") or {}
    return {
        "package": ev.get("package"), "target": ev.get("target"),
        "mode": ev.get("mode"), "retention": ev.get("retention"),
        "files": ev.get("files"), "projects": ev.get("projects"),
        "contains_credentials": ev.get("contains_credentials"),
        "auth_files": ev.get("auth_files"),
        "conflicts": ev.get("conflicts") or [],
        "identical": ev.get("identical") or [],
        "identical_count": ev.get("identical_count"),
        "config_changes": ev.get("config_changes") or [],
        "unresolved": ev.get("unresolved") or [],
        "rewritten_files": ev.get("rewritten_files") or [],
    }


def _refused(code: str, preview: dict, shown: dict, errors=None) -> dict:
    """A refusal that carries the preview's own errors, never a traceback."""
    lines = list(errors or []) + list(preview.get("errors") or [])
    return result("migration_restore", ok=False, code=code,
                  evidence=shown, errors=write_phase.capped(lines),
                  warnings=list(preview.get("warnings") or []))


def render(out: dict, *, as_json: bool = False) -> int:
    """Print one export/restore result; returns the exit code (0 ok, 1 refused)."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2,
                                    default=str) + "\n")
        return 0 if out["ok"] else 1
    ev = out.get("evidence") or {}
    for line in out.get("errors") or []:
        print(f"{out['operation']}: {line}", file=sys.stderr)
    for warn in out.get("warnings") or []:
        print(f"WARN {warn}", file=sys.stderr)
    if out["operation"] == "migration_export":
        return _render_export(out, ev)
    if not out["ok"]:
        _render_refused(out, ev)
        return 1
    _render_restored(out, ev)
    return 0


def _render_export(out: dict, ev: dict) -> int:
    if not out["ok"]:
        print(f"export FAILED {out['code']}", file=sys.stderr)
        return 1
    print(f"export ok  {ev.get('package')}")
    print(f"  files={ev.get('counts', {}).get('files')} "
          f"projects={ev.get('projects')} auth_files={ev.get('auth_files')}")
    if ev.get("contains_credentials"):
        print("  WARN 包内含 auth（base64）：用完请删除本包", file=sys.stderr)
    return 0


def _render_refused(out: dict, ev: dict) -> None:
    """What the operator needs to fix, in the order the refusal names them."""
    for row in ev.get("conflicts") or []:
        print(f"  conflict {row['path']}: {row['reason']}", file=sys.stderr)
    for row in ev.get("unresolved") or []:
        label = "必须绑定" if row.get("binding_required") else "无法绑定"
        print(f"  unresolved {row.get('file')}:{row['key']}={row['value']}"
              f"（{label}）", file=sys.stderr)
    print(f"restore REFUSED {out['code']}", file=sys.stderr)


def _render_restored(out: dict, ev: dict) -> None:
    """Changes, the window, then the start command -- which is not run here."""
    window = ev.get("retention") or {}
    print(f"restore ok  {ev.get('package')} -> {ev.get('target')}")
    print(f"  mode={ev.get('mode')} files={ev.get('files')} "
          f"moved={ev.get('moved')} identical={ev.get('identical_count')}")
    print(f"  window history={window.get('history_days')}d "
          f"artifacts={window.get('artifact_days')}d "
          f"measured={window.get('measured_at')}")
    for row in ev.get("config_changes") or []:
        print(f"  ~ {row.get('file')}:{row['key']}: "
              f"{row['before']} -> {row['after']}")
    if ev.get("backup"):
        print(f"  backup={ev['backup']}（旧目标保留，未删除）")
    print(f"  启动（未执行）：{ev.get('start_command')}")


def _full_only(parser) -> None:
    """Narrow the shared ``--mode`` to ``full`` on the export subcommand.

    ``--mode`` is a common option (``observe``/``assist`` for the engine), so a
    second ``--mode`` would be a conflicting option string. This re-points the
    one that exists: a migration needs the runtime state, and ``config_only`` is
    refused by :func:`export` with the reason rather than by argparse silently.
    """
    for action in parser._actions:
        if "--mode" in action.option_strings:
            action.choices = ["full"]
            action.default = "full"
            action.help = "full only: a migration needs the runtime state"
            return


def register(sub, cli_options) -> None:
    """Register ``export`` / ``restore`` on ``sub`` (P2-3's one CLI).

    The parser lives beside the handlers, the rule ``cli_archive`` already
    follows: this keeps the pair a closed unit and keeps ``cli_parser`` from
    growing by a block per milestone.
    """
    p_export = sub.add_parser(
        "export", help="write one migration package of a workbench root")
    cli_options.add_common(p_export, suppress=True)
    p_export.add_argument("--root", default=None, help="workbench directory")
    p_export.add_argument("--out", default=None,
                          help="where to write the package (default: <root>/backups)")
    _full_only(p_export)
    p_export.add_argument("--include-auth", action="store_true",
                          help="include auth/ as base64 (delete the package after)")
    p_export.add_argument("--history-days", type=int, default=None,
                          help="history window in days (default: the exporter's 30)")
    p_export.add_argument("--artifact-days", type=int, default=None,
                          help="artifact window in days (default: the exporter's 7)")
    p_export.add_argument("--json", action="store_true", help="machine-readable result")
    p_export.set_defaults(func=cmd_export)

    p_restore = sub.add_parser(
        "restore", help="import a package: verify, preview, back up, stage, move in")
    cli_options.add_common(p_restore, suppress=True)
    p_restore.add_argument("--package", required=True, help="the package directory")
    p_restore.add_argument("--target", required=True, help="the root to write into")
    p_restore.add_argument("--dry-run", action="store_true",
                           help="preview only: show changes, conflicts and the window")
    p_restore.add_argument("--yes", action="store_true",
                           help="confirm the write (never skips the preview)")
    p_restore.add_argument("--remap", action="append", default=[],
                           metavar="KEY.DIR=NEW",
                           help="where a value now belongs, e.g. rust.cwd=/new/rust; "
                                "repeatable, applied by preview and by the write")
    p_restore.add_argument("--session-root", default="",
                           help="the session root the new deployment uses")
    p_restore.add_argument("--json", action="store_true", help="machine-readable result")
    p_restore.set_defaults(func=cmd_restore)


def cmd_export(args) -> int:
    """``export``: one package of a workbench root, with the requested window."""
    out = export(getattr(args, "root", None), out=getattr(args, "out", None),
                 include_auth=bool(getattr(args, "include_auth", False)),
                 mode=getattr(args, "mode", "full") or "full",
                 history_days=getattr(args, "history_days", None),
                 artifact_days=getattr(args, "artifact_days", None))
    return render(out, as_json=bool(getattr(args, "json", False)))


def cmd_restore(args) -> int:
    """``restore``: the whole ordered import behind one confirmation."""
    remaps, problem = parse_remaps(getattr(args, "remap", None))
    if problem:
        return render(result("migration_restore", ok=False, code="bad_remap",
                             errors=[problem]),
                      as_json=bool(getattr(args, "json", False)))
    out = restore(getattr(args, "package", None), getattr(args, "target", None),
                  dry_run=bool(getattr(args, "dry_run", False)),
                  yes=bool(getattr(args, "yes", False)), remaps=remaps,
                  session_root=getattr(args, "session_root", "") or "")
    return render(out, as_json=bool(getattr(args, "json", False)))


def parse_remaps(pairs) -> tuple[dict, str]:
    """``["rust.cwd=D:/x", ...]`` -> ``({"rust.cwd": "D:/x"}, "")``.

    A malformed pair is refused rather than skipped: ``--remap rust.cwd`` doing
    nothing would leave the preview reporting "unresolved" for a value the
    operator believes they just placed.
    """
    out: dict = {}
    for raw in pairs or ():
        text = str(raw or "").strip()
        if not text:
            continue
        key, sep, new = text.partition("=")
        key, new = key.strip(), new.strip()
        if not sep or not key or not new:
            return {}, f"--remap 需要 KEY.DIR=NEW 形式，实际 {text!r}"
        if "." not in key:
            return {}, f"--remap 的键要写成 <项目>.<字段>，实际 {key!r}"
        out[key] = new
    return out, ""

def main(argv=None) -> int:
    """``python -m super_agent.migration export|restore``: a real entry point.

    ``cli_parser.build_parser`` imports the handlers **inside** the function, so
    asking it for a parser here does not import this module twice: the command
    is registered by ``register`` exactly as it is for ``python -m
    super_agent.cli``, and only the two commands this module owns are accepted.
    A bare invocation prints usage instead of silently doing nothing, which is
    what an entry point with no ``main`` did before.
    """
    from . import cli_parser

    parser = cli_parser.build_parser()
    args = parser.parse_args(argv)
    # Compared by **name**, not identity: ``python -m super_agent.migration``
    # makes this file ``__main__`` while ``cli_parser`` imports it again as
    # ``super_agent.migration``, so the registered handler is an equal function
    # object from a different module instance.
    if getattr(getattr(args, "func", None), "__name__", "") not in (
            "cmd_export", "cmd_restore"):
        parser.print_help()
        print("只支持 export / restore：python -m super_agent.migration "
              "export|restore ...", file=sys.stderr)
        return 2
    try:
        return args.func(args)
    except (OSError, ValueError) as exc:
        print(f"migration: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["ERROR_CAP", "MARKER_REL", "STAGE_PREFIX", "cmd_export", "cmd_restore",
           "export", "main", "parse_remaps", "register", "render", "restore"]
