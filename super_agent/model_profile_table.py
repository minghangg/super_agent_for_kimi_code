"""The model profile table: what a valid one is, and the three-level pick (#162).

Why this module exists
----------------------
``pick_worker_model`` and ``dispatch_adapter`` each carried their own copy of
"``schema_version`` present, ``rotation`` a non-empty list of ``{model, effort}``,
every profile carries ``model`` and ``effort``". Adding a layer to that shape
would have meant writing the new rule twice, so the shape lives here once and
both callers ask this module.

Two layers of role profiles
---------------------------
* ``profiles.<role>`` -- the global answer. This is what every dispatch got
  before #162, and a table without a ``projects`` key keeps exactly that
  behaviour.
* ``projects.<project>.profiles.<role>`` -- an optional override, written only
  for the roles a project wants to differ. A project that omits a role inherits
  the global one; a role nobody declares falls back to the built-in default.

``rotation`` is deliberately **not** project-scoped (user ruling 2026-10-31: the
rotation spreads one model family's daily quota across workers, and splitting it
per project would break that). A project entry carrying ``rotation`` is a config
error rather than a silent no-op -- silently ignoring it would leave a project
believing its rotation applies.

Sources, and why two names exist
--------------------------------
A hit reports which layer answered: ``project`` / ``role`` / ``fallback`` when a
project was named, ``config`` / ``fallback`` when it was not. The second pair is
what the table already reported before this layer existed; keeping it is what
makes 判据 1 ("a v1 table behaves exactly as before, no WARN") true for the
consumers that read ``source``.
"""
from __future__ import annotations

import sys

#: The fields every profile entry must carry. ``thinking`` stays optional and is
#: derived from ``effort`` by callers, as it was before #162.
FIELDS = ("model", "effort")

#: Built-in default (ISS-32): used when the table is absent, malformed, or has
#: no entry for the role. User ruling 2026-11-02 keeps workers on this model.
FALLBACK_PROFILE = {"model": "cb-deepseek-v4.1-flash", "effort": "high",
                    "thinking": "high"}

#: ``schema_version`` values this module understands. 1 = no project layer;
#: 2 = ``projects`` allowed. Both load, because a deployment upgrades its file
#: on its own schedule and a new reader must not refuse the old file.
SCHEMA_VERSIONS = (1, 2)


class UnknownProject(RuntimeError):
    """``--project X`` named a project the table does not declare.

    Deliberately not "fall back to the global profile": "the project name is a
    typo" and "this project has no model of its own" are different events, and
    folding them together makes a typo run silently on the wrong model.
    """


def warn(msg: str) -> None:
    print(f"[WARN] model_profiles: {msg}", file=sys.stderr)


def entry_ok(entry) -> bool:
    """Is this one profile usable? Both required fields, both non-empty strings."""
    return isinstance(entry, dict) and all(
        isinstance(entry.get(k), str) and entry.get(k) for k in FIELDS)


def projects_problem(projects) -> str:
    """Why the ``projects`` layer is unusable, or ``""`` when it is fine.

    Returning a sentence instead of raising keeps the caller's discipline: a bad
    table is *reported and ignored as a whole*, never half-applied, because a
    half-applied table is a deployment running on models nobody declared.
    """
    if projects is None:
        return ""
    if not isinstance(projects, dict):
        return "projects 不是对象"
    for name, entry in projects.items():
        if not isinstance(entry, dict):
            return f"projects[{name}] 不是对象"
        if "rotation" in entry:
            return f"projects[{name}] 带 rotation：轮换不支持项目维度"
        profiles = entry.get("profiles")
        if profiles is None:
            continue
        if not isinstance(profiles, dict):
            return f"projects[{name}].profiles 不是对象"
        for role, prof in profiles.items():
            if not entry_ok(prof):
                return f"projects[{name}].profiles[{role}] 缺 model/effort"
    return ""


def table_problem(data) -> str:
    """Why the dispatcher would **reject this whole table**, or ``""``.

    This is the one place that answers 「派单器认不认这张表」. It exists because
    the answer was written twice and the two copies disagreed: the page validated
    only the ``projects`` layer while :func:`super_agent.pick_worker_model.load_profiles`
    also rejected a bad ``schema_version``, an empty ``rotation`` and a single
    incomplete ``profiles.<role>``. A page that said 「这个角色跑 QA-REAL」 over a
    table the dispatcher had thrown away was wrong in the one direction nobody
    recovers from — the operator changes a row, saves, and nothing moves.

    The sentence names the *first* problem, like every other check here: a list
    of eleven defects is read as one, and the operator fixes them one at a time.

    Deliberately **not** a validation of ``projects`` alone and not a suggestion:
    every caller that must know whether the table is in force asks this, and
    ``load_profiles`` refuses exactly when this is non-empty.
    """
    if not isinstance(data, dict):
        return f"顶层不是对象（实际 {type(data).__name__}）"
    if "schema_version" not in data:
        return "缺 schema_version"
    version = data.get("schema_version")
    if version not in SCHEMA_VERSIONS:
        return f"schema_version={version!r} 不认识（支持 {SCHEMA_VERSIONS}）"
    rotation = data.get("rotation")
    if not isinstance(rotation, list) or not rotation:
        return "rotation 不是非空列表"
    for index, candidate in enumerate(rotation):
        if not entry_ok(candidate):
            return f"rotation[{index}] 缺 model/effort"
    profiles = data.get("profiles")
    if not isinstance(profiles, dict):
        return "profiles 不是对象"
    for role, profile in profiles.items():
        if not entry_ok(profile):
            return f"profiles[{role}] 缺 model/effort"
    return projects_problem(data.get("projects"))



def projects_of(table: dict) -> dict:
    projects = (table or {}).get("projects")
    return projects if isinstance(projects, dict) else {}


def has_project_layer(table: dict) -> bool:
    """True when the table declares a ``projects`` layer at all.

    A schema 1 table has none; :func:`table_problem` accepts that as a valid
    table, so an explicit ``--project`` must not be read as a typo against an
    absent layer. Without the layer the key falls back to the global role
    profile and the caller warns that the project has no override (#3). A table
    that *has* the layer still refuses a name it does not list (#162 判据 5).
    """
    return isinstance(table, dict) and isinstance(table.get("projects"), dict)


def check_project(table: dict, project: str) -> None:
    """Raise :class:`UnknownProject` unless ``project`` is declared.

    Three tables are answered without a refusal:

    * an empty ``table`` means "no usable table" (missing or malformed file),
      which the caller already reports as a WARN and degrades to the built-in
      default;
    * a table without a ``projects`` layer (schema 1) has no project dimension
      at all; ``--project`` falls back to the global role profile with the
      "no project override" WARN instead of being called a typo.

    A table that declares the layer still refuses any name it does not list:
    "the project name is a typo" and "this project has no model of its own"
    stay different events.
    """
    key = str(project or "").strip()
    if not key or not isinstance(table, dict) or not table:
        return
    if not has_project_layer(table):
        return
    known = projects_of(table)
    if key not in known:
        names = "/".join(sorted(known)) or "(表里没有 projects 层)"
        raise UnknownProject(f"未知项目 `{key}`：画像表已登记的项目为 {names}")


def pick(table: dict, role: str, project: str = "", *,
         lenient: bool = False, quiet: bool = False) -> tuple[dict, str]:
    """``(profile, source)`` for a role, optionally for one project.

    Order: ``projects.<project>.profiles.<role>`` -> ``profiles.<role>`` ->
    :data:`FALLBACK_PROFILE`. Nothing here writes, and an empty ``table`` (a
    missing or malformed file) answers with the fallback plus a WARN -- the same
    degradation the module had before the project layer existed.

    ``lenient`` marks a project key the caller *inferred* (the session
    directory's basename) rather than read from a flag: an undeclared inferred
    key is not a typo, so it degrades to the global profile instead of raising.
    An explicit key must be declared -- "the project name is wrong" and "this
    project has no model of its own" are different events.

    ``quiet`` suppresses the fallback WARN. The caller that needs it is the
    page's matrix (#180): it renders every (project, role) cell, so the ordinary
    case -- a role nobody declared -- would print one WARN per cell. A caller
    that asks for silence owes the reader the same fact on the page, which is
    what the matrix's 「内置默认」 column is.
    """
    table = table if isinstance(table, dict) else {}
    key = str(project or "").strip()
    if key and lenient and key not in projects_of(table):
        key, project = "", ""
    if key:
        check_project(table, key)
        entry = ((projects_of(table).get(key) or {}).get("profiles") or {}).get(role)
        if entry_ok(entry):
            return dict(entry), "project"
    entry = (table.get("profiles") or {}).get(role)
    if entry_ok(entry):
        if key and not has_project_layer(table) and not quiet:
            warn(f"项目 `{key}` 在画像表里没有覆盖，角色 `{role}` 用的是全局画像"
                 f"（source=role）；要按项目定就在表里登记 "
                 f"projects.{key}.profiles.{role}")
        return dict(entry), "role" if key else "config"
    if quiet:
        return dict(FALLBACK_PROFILE), "fallback"
    if key:
        warn(f"角色 `{role}` 在项目 `{key}` 与全局都缺画像（或字段不全），回退内置默认")
    elif role:
        warn(f"没有角色 `{role}` 的画像（或字段不全），回退内置默认")
    return dict(FALLBACK_PROFILE), "fallback"


__all__ = ["FALLBACK_PROFILE", "SCHEMA_VERSIONS", "UnknownProject", "check_project",
           "entry_ok", "has_project_layer", "pick", "projects_of",
           "projects_problem", "warn"]
