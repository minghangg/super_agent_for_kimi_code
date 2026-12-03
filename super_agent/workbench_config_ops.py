"""The single-field configuration writes: roles, display, model, bin (#151).

Why this module exists
----------------------
#151's write half is nine operations over four files. The three that edit the
**project table** have their own module (:mod:`super_agent.workbench_config_projects`)
because their mistakes are silent and their checks are the strictest. What is
left is this: **one field each on a document**.

They share one property the project table does not: **none of them can make a
project unreachable.** A wrong display zone prints the wrong hour, a wrong model
wastes quota, a wrong alias changes how a comment is attributed — all bad, none
of them silent in the same way. That is why the checks here are per-value
(``timefmt.zone``, the role table's own accept set) and the warnings carry the
consequence instead of a refusal.

The two whole-file imports moved to :mod:`super_agent.workbench_config_imports`
in #179: they merge a body into a file rather than setting one value, and their
failures are cross-file. The rule-layer operations live in
:mod:`super_agent.workbench_config_charter`.
"""
from __future__ import annotations

import json
from pathlib import Path

from .workbench_config_plan import (  # re-exported: one import for callers
    IMMEDIATE,
    NEEDS_RESTART,
    NEXT_DISPATCH,
    plan,
    rel,
    rooted,
)
from .workbench_config_projects import allowlist_path, read_project_table


# ------------------------------------------------------------------- R 组
def role_update(root, doc: dict, body: dict) -> dict:
    """R1: aliases / prefix / ``delivery_prefix`` for one role.

    The target is **the file the readers read** (:func:`super_agent.role_config.table_path`),
    not a guess: the first version wrote ``<root>/config/roles.local.json`` while
    the CLI read ``<checkout>/config/…`` and ``role_config`` read it relative to
    the CWD, so a save reported success and changed nothing (QA P0-3). If that
    file cannot be resolved — or it lives outside the workbench so this write
    would edit a deployment's checkout — the operation **refuses** instead of
    writing a file nothing opens.

    The warning counts what a prefix change touches: a prefix is what every
    historical comment is attributed by, so 「受影响的历史评论」 is not a number
    this can produce from the config (comments live on GitHub), and the honest
    sentence says so instead of inventing a count.
    """
    from . import role_config

    path = role_config.table_path()
    target_rel = rel(root, path)
    try:
        current = (json.loads(path.read_text(encoding="utf-8"))
                   if path.is_file() else {})
    except (OSError, ValueError) as exc:
        return plan(target=target_rel, document={}, restart=IMMEDIATE,
                    code="roles_unreadable",
                    errors=[f"{target_rel} 读不出，未写入：{type(exc).__name__}: {exc}"])
    if not isinstance(current, dict):
        current = {}
    roles = current.setdefault("roles", {})
    symbol = str(body.get("role") or "").strip().lower()
    from . import role_config

    if symbol not in role_config.BUILTIN_ROLES:
        return plan(target=target_rel, document=current, restart=IMMEDIATE,
                    code="role_unknown",
                    errors=[(f"角色只能是 {', '.join(role_config.BUILTIN_ROLES)}，"
                             f"实际 {symbol!r}")])
    spec = roles.setdefault(symbol, {})
    if "aliases" in body:
        spec["aliases"] = [str(a).strip().lower() for a in (body["aliases"] or [])
                           if str(a).strip()]
    if "prefix" in body:
        spec["prefix"] = str(body["prefix"] or "").strip()
    if "delivery_prefix" in body:
        spec["delivery_prefix"] = str(body["delivery_prefix"]).strip() or None
    warnings = [("角色前缀决定评论归属：改后**历史评论的归属判据随之变化**；"
                 "受影响的历史评论数只有 GitHub 侧能算，本页不猜")]
    if not role_config.inside(path, root):
        # The reader lives in the checkout, so a workbench whose root is elsewhere
        # edits a file outside it. Saying so is the difference between "changed a
        # deployment setting" and "edited my source tree".
        warnings.append(f"角色表在**工作台根之外**：{path}（读取方读的就是这一份，"
                        "所以改它才生效；但本操作会写工作台根外的文件）")
    prefix = str(spec.get("prefix") or "")
    if symbol == role_config.SUPERVISOR and prefix and \
            prefix.lower() not in {p.lower() for p in role_config.ACCEPT_PREFIXES}:
        warnings.append(f"supervisor 前缀 {prefix!r} 不在引擎接受集 "
                        f"{role_config.ACCEPT_PREFIXES} 内：该角色的裁决行会被读成 unreadable")
    return plan(target=target_rel, document=current, restart=IMMEDIATE,
                warnings=warnings, extra={"role": symbol, "spec": spec})


def display_tz_update(root, doc: dict, body: dict) -> dict:
    """T1: ``display_tz``. Printing only — storage stays UTC (#144)."""
    zone = str(body.get("display_tz") or "").strip()
    from . import timefmt

    try:
        timefmt.zone(zone)
    except timefmt.TimefmtError as exc:
        return plan(target="config/agent.json", document=doc, restart=NEEDS_RESTART,
                    code="bad_zone", errors=[str(exc)])
    candidate = json.loads(json.dumps(doc))
    before = candidate.get("display_tz")
    candidate["display_tz"] = zone
    if before == zone:
        return plan(target="config/agent.json", document=doc, restart=NEEDS_RESTART,
                    code="no_change", errors=["display_tz 未变化"])
    return plan(target="config/agent.json", document=candidate, restart=NEEDS_RESTART,
                warnings=["只影响打印；存储一律 UTC（#144 口径）"], extra={"zone": zone})


def trash_root_update(root, doc: dict, body: dict) -> dict:
    """P3: set ``paths.trash_root``. Global, shared, and one declared key.

    The warning is 判据 6: a bin inside a project's working tree is refused by the
    artifact design's 「不进入项目 Git 工作树」, so the preview says which project
    it collides with. Nothing is migrated — 边界「不迁移已有 trash/ 内容」 — and the
    warning says that too, because an operator who expects the old files to move
    would otherwise find an empty new bin and a full old one.
    """
    from . import workbench_trash

    raw = str(body.get("trash_root") or "").strip()
    candidate = json.loads(json.dumps(doc))
    paths = candidate.setdefault("paths", {})
    if raw:
        paths["trash_root"] = raw
    else:
        paths.pop("trash_root", None)
    path, source = workbench_trash.resolve(raw, root=root)
    shadowed = workbench_trash.shadows_packed(path, root)
    if shadowed:
        # The bin would cover a directory the backup exists to carry, so the
        # whole of it (``data/``, ``config/``…) would leave every package. The
        # plan refuses rather than warning: a backup that silently drops the
        # runtime state is the one outcome no later check catches (QA P0-4).
        return plan(target="config/agent.json", document=doc,
                    restart=NEEDS_RESTART, code="trash_over_packed",
                    errors=[(f"回收站地址 {path} 落在备份必收目录 {shadowed}/ 上："
                             "备份会把整棵目录排除掉。换一个目录，或改到根外")])
    warnings = []
    if not raw:
        warnings.append("已清空 trash_root：回收站回到默认地址（<root>/trash）")
    collision = workbench_trash.inside_cwd_warning(path, _project_cwds(root, doc))
    if collision:
        warnings.append(collision)
    warnings.append("改地址不迁移已有内容：旧目录的垃圾原地不动，新地址只放新内容")
    verdict = workbench_trash.probe(path)
    if verdict["problem"]:
        warnings.append(verdict["problem"])
    return plan(target="config/agent.json", document=candidate,
                restart=NEEDS_RESTART, warnings=warnings,
                extra={"trash_root": str(path), "source": source})


def _project_cwds(root, doc: dict) -> list[str]:
    """Every project's ``cwd`` from the allowlist — the trees 判据 6 measures against."""
    try:
        table = read_project_table(root, doc)
    except (OSError, ValueError):
        return []
    return [str(entry["cwd"]) for entry in (table.get("projects") or {}).values()
            if isinstance(entry, dict) and str(entry.get("cwd") or "").strip()]


# ------------------------------------------------------------------- M 组
def model_update(root, doc: dict, body: dict) -> dict:
    """M3: one role's ``model``/``effort``/``thinking`` in the profiles table.

    No project dimension (ruling C): the table is per role, globally, and the
    operation refuses a ``project`` key rather than accepting one and ignoring it.
    """
    declared = str((doc.get("engine") or {}).get("model_profiles_path")
                   or (doc.get("models") or {}).get("profiles_file") or "").strip()
    path = Path(declared) if declared else rooted(root, "config/model_profiles.json")
    if not path.is_absolute():
        path = rooted(root, path)
    target = rel(root, path)
    if "project" in body:
        return plan(target=target, document={}, restart=NEXT_DISPATCH,
                    code="project_dimension_unsupported",
                    errors=[("模型分配没有项目维度（裁定 C）：请按角色改，"
                             "项目级分配见 #162")])
    try:
        current = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        # An absent table is not a refusal: the operation's job is to assign a
        # model to a role, and the first write to a deployment that never had a
        # table is a legitimate way to create one. The rotation stays empty, so
        # the dispatcher keeps its built-in default until someone adds it.
        current = {"schema_version": 1, "rotation": [], "profiles": {}}
    except (OSError, ValueError) as exc:
        return plan(target=target, document={}, restart=NEXT_DISPATCH,
                    code="profiles_unreadable",
                    errors=[f"{target} 读不出：{type(exc).__name__}: {exc}"])
    if not isinstance(current, dict):
        return plan(target=target, document={}, restart=NEXT_DISPATCH,
                    code="profiles_shape", errors=[f"{target} 顶层不是对象"])
    role = str(body.get("role") or "").strip().lower()
    if not role:
        return plan(target=target, document=current, restart=NEXT_DISPATCH,
                    code="role_required", errors=["需要 role（要改哪个角色）"])
    profiles = current.setdefault("profiles", {})
    spec = dict(profiles.get(role) or {})
    for key in ("model", "effort", "thinking"):
        if key in body and body[key] not in (None, ""):
            spec[key] = str(body[key]).strip()
    if not spec.get("model") or not spec.get("effort"):
        return plan(target=target, document=current, restart=NEXT_DISPATCH,
                    code="profile_incomplete",
                    errors=[f"{role} 的画像必须同时有 model 与 effort（现有 {spec}）"])
    profiles[role] = spec
    return plan(target=target, document=current, restart=NEXT_DISPATCH,
                warnings=["新派单起生效；在飞会话不改（模型在会话创建时确定）"],
                extra={"role": role, "profile": spec})


__all__ = ["allowlist_path", "display_tz_update", "model_update", "role_update",
           "trash_root_update"]
