"""Rendering for the workbench commands: ``cli init`` / ``cli inspect``.

Why this module exists (#81 里程碑 1, QA 7245728744 P1-4)
-------------------------------------------------------
``cli.py`` owed a 5 % reduction and had to gain two commands. Keeping the
rendering there made the file grow, which is the failure mode the line rule
exists to catch. The split is real, not cosmetic: these two functions do nothing
but turn a service result into text and an exit code, and they touch no engine,
no store and no argument parser.

Exit codes are a contract a script depends on, so they are defined once here:

* ``inspect``: 0 resolved, 1 resolved with warnings, 2 nothing resolved;
* ``init``: 0 written, 1 refused or failed.

Both mirror ``doctor``'s 0/1/2 split, so one habit covers all three.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import workbench_onboarding


def render_inspect(out: dict, *, as_json: bool = False) -> int:
    """Print one ``inspect`` result and return its exit code."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        if not out["ok"]:
            return 2
        return 1 if out["warnings"] else 0
    for line in out["errors"]:
        print(f"inspect: {line}", file=sys.stderr)
    if not out["ok"]:
        return 2
    ev = out["evidence"]
    print(f"workbench  root={ev['root']} source={ev['root_source']}")
    print(f"config     {ev['config_path']} exists={ev['config_exists']} "
          f"revision={ev['revision'] or '-'} schema={ev['schema_version']}")
    missing = [k for k, v in ev["dirs"].items() if not v]
    print(f"dirs       present={sum(1 for v in ev['dirs'].values() if v)}"
          f"/{len(ev['dirs'])}" + (f" missing={','.join(missing)}" if missing else ""))
    token = ev["token"]
    print(f"token      env={token['env']} env_present={token['env_present']} "
          f"file={token['file']} bytes={token['file_bytes']} "
          f"configured={token['configured']}")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 1 if out["warnings"] else 0


def render_init(out: dict, *, as_json: bool = False) -> int:
    """Print one ``init`` result and return its exit code."""
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        return 0 if out["ok"] else 1
    for line in out["errors"]:
        print(f"init: {line}", file=sys.stderr)
    if not out["ok"]:
        return 1
    ev = out["evidence"]
    print(f"initialized {ev['root']}  created={len(ev['created'])} entries")
    for name in ev["created"]:
        print(f"  + {name}")
    # #P1-1: one variable is the step. The other two are derived by the loader,
    # so printing them as required steps taught newcomers to export three.
    print("next: 设这一个变量，再跑 doctor 核对（config/allowlist 由根推导）：")
    print(f"  {workbench_onboarding.ROOT_ENV}={ev['root']}")
    return 0


def doctor_project_view(project, config_file, overrides, resolve_path) -> int:
    """``doctor --project``: one project's environment document (ISS-101).

    Moved out of ``cli.cmd_doctor`` (#81 里程碑 1). It returns before any engine
    exists, so it works with no bus, no source and no network -- the file is the
    whole answer -- which makes it a rendering subject, not a command subject.

    ``resolve_path`` is passed in rather than imported so the one path rule stays
    in ``cli`` where it already lived; a second copy here would be the split the
    QA charter forbids.
    """
    from . import agent_config, cli_report
    from . import config as config_mod

    cfg = config_mod.load(config_file, overrides)
    raw = str((cfg.get("paths") or {}).get("project_env_dir") or "").strip()
    # A ``--config`` file is the layer the operator typed **this run**, so it
    # outranks the private file. The loader merges overrides last (right for the
    # engine: the private file is the deployment's answer), so for this one view
    # the file is re-read on top. Without this an explicit ``--config`` silently
    # answered from agent.json -- measured: rc=1 "unregistered" against a
    # directory nobody named.
    origin = ""
    if config_file:
        resolved = Path(os.path.expanduser(str(config_file))).resolve()
        declared = str((config_mod._read_json(resolved).get("paths") or {})
                        .get("project_env_dir") or "").strip()
        if declared:
            raw = declared
        origin = str(resolved)
    else:
        origin = str(agent_config.config_path())
    return cli_report.doctor_project(project, resolve_path(raw), origin)


def workbench_line() -> list[str]:
    """The ``doctor`` workbench line, plus a WARN per missing required directory.

    A root that cannot be resolved produces the refusal text instead of a guessed
    path: the rule exists because a wrong root is worse than no answer.

    The recycle bin is printed with its **source** (#151 P3): an address that came
    from configuration and one that is the default look identical otherwise, and
    "which directory is actually in use" is the question ``doctor`` is asked.
    """
    from . import agent_config, workbench_layout, workbench_root, workbench_service

    try:
        # Through the loader, not ``resolve_root(None)``: the short call knew
        # nothing about the two written keys, so ``doctor`` reported "not
        # configured" for a deployment the engine was using (QA 7276291136 P0 —
        # measured: ``autostart`` resolved while this line said «未解析»).
        root, source = agent_config.root()
    except workbench_root.WorkbenchRootMissing as exc:
        return [f"workbench unresolved ({exc})"]
    doc: dict = {}
    config_path = root / "config" / "agent.json"
    lines = []
    if config_path.is_file():
        try:
            doc = agent_config.peek(config_path)
        except agent_config.AgentConfigError as exc:
            doc = {}                # ``inspect`` is the call that refuses a bad file
            lines.append(f"WARN agent 配置校验：{exc}")
        try:
            raw_doc = json.loads(config_path.read_text(encoding="utf-8"))
            from . import agent_config_validation as validation

            audit = validation.audit(raw_doc, path=config_path)
            lines.append(
                "agent-config audit unknown="
                + (",".join(audit["unknown"]) or "-")
                + " private=" + (",".join(audit["private_sections"]) or "-")
                + " legacy=" + (",".join(x["key"] for x in audit["legacy"]) or "-"))
        except (OSError, ValueError):
            pass
    engine_path = root / "engine.json"
    if engine_path.is_file():
        try:
            from . import workbench_ui_legacy as legacy_mod

            engine_doc = json.loads(engine_path.read_text(encoding="utf-8"))
            lines.extend("WARN " + line for line in legacy_mod.warnings_for_doc(
                engine_doc, root))
        except (OSError, ValueError):
            pass
    bin_path, bin_source = workbench_layout.trash_dir(root, doc)
    lines.insert(0, (f"workbench root={root} source={source} "
                     f"data={root / 'data'} state={root / 'state'} "
                     f"trash={bin_path} trash_source={bin_source}"))
    for name in workbench_service.REQUIRED_DIRS:
        if not (root / name).is_dir():
            lines.append(f"WARN workbench 缺目录 {name}/：内容缺＝没装好")
    # A resolved root is not yet "the shell uses this root": ``paths`` above is
    # read from the private file and the allowlist, and both have their own
    # variables. Printing the answer here is what turns a root the reader just
    # built into a root ``doctor`` describes (#205).
    owed = workbench_onboarding.missing(root, doc)
    if owed:
        lines.append("WARN workbench 根已解析，但 shell 还没指向它（缺 "
                     + "、".join(owed) + "）：下面的 paths 行描述的是本仓，"
                     "不是这个根。设上这个变量再跑一次")
        for line in workbench_onboarding.shell_lines(root):
            lines.append(f"  {line}")
    return lines


def render_backup(out: dict, *, as_json: bool = False) -> int:
    """Print one ``backup_create`` result and return its exit code.

    ``config_only`` is a qualified success, so it exits 0 like a full backup but
    says so in the first line: a script that treats "0" as "complete" would
    otherwise migrate from a package that never held the runtime state.
    """
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        return 0 if out["ok"] else 1
    for line in out["errors"]:
        print(f"backup: {line}", file=sys.stderr)
    if not out["ok"]:
        return 1
    ev = out["evidence"]
    print(f"backup {ev['mode']} {ev['package']}")
    print(f"  files={ev['counts']['files']} bytes={ev['counts']['bytes']} "
          f"excluded={ev['excluded']} operation={out['operation_id']}"
          f" code={out['code']}")
    for rule, count in sorted((ev.get("excluded_reasons") or {}).items()):
        print(f"  - excluded[{rule}]={count}")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 0


def render_backup_verify(out: dict, *, as_json: bool = False) -> int:
    """Print one ``backup_verify`` result and return its exit code.

    Exit 1 for every failure, with each reason on its own ``verify:`` line: the
    operator needs the file it names, not a summary of how many were wrong.
    """
    if as_json:
        sys.stdout.write(json.dumps(out, ensure_ascii=False, indent=2, default=str) + "\n")
        return 0 if out["ok"] else 1
    for line in out["errors"]:
        print(f"verify: {line}", file=sys.stderr)
    if not out["ok"]:
        print(f"verify FAILED {out['code']} errors={len(out['errors'])}",
              file=sys.stderr)
        return 1
    ev = out["evidence"]
    print(f"verify ok {ev['package']}")
    print(f"  checked={ev['checked']} mode={ev['mode']} "
          f"schema={ev['schema_version']} operation={ev.get('operation_id')}")
    for warn in out["warnings"]:
        print(f"WARN {warn}", file=sys.stderr)
    return 0


__all__ = ["doctor_project_view", "render_backup", "render_backup_verify",
           "render_init", "render_inspect", "workbench_line"]
