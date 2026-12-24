"""The project-table schema: one entry's fields, checked once (#151, #182).

Why this module exists
----------------------
:func:`super_agent.allowlist.validate` was the last body in ``allowlist.py`` that
was pure: no file, no cache, no reload trigger — it takes a dict and either returns
a normalised copy or raises. That belonged next to the other schema rules all
along, and by the time #182 added a field it was also the reason a 448-line file
could not grow again. Moving it out is the cleaning that rule asks for; the field
it unblocked is ``credentials.git``.

Nothing here reads a file or decides whether a table is in force — that is
``ProjectAllowlist``'s job. This module answers one question: is this mapping a
legal project table, and what does it look like normalised?
"""
from __future__ import annotations

import copy

from . import credential_ref

SCHEMA_VERSION = 1
MODES = ("observe", "assist")
CREATION_MODES = ("pm_created",)
ACTIONS = frozenset({
    "collect", "reconcile", "send", "comment", "bind", "assign", "fetch",
    "archive", "reconcile_close", "close", "dispatch", "bus_inject",
    "create_worker", "create_qa",
})
CREATION_ACTIONS = frozenset({"create_worker", "create_qa"})
DEFAULT_ACTIONS = ("collect", "reconcile")

#: Fields a local overlay may override. Everything else is inherited from the
#: tracked file: the overlay adds a deployment fact (the real repository name),
#: it is not a second place to define project policy.
OVERLAY_FIELDS = ("repo", "issues", "actions", "mode", "roles", "at_mode")

#: Every field one project entry may carry. The four after ``at_mode`` are the
#: ``ProjectSpec`` inputs (P3-1): without them declared here, a deployment that
#: wrote ``rules_root`` would have been normalised to the eight old fields and
#: the value silently dropped -- which is exactly the "looks configured, read by
#: nothing" shape P1-2 B removed one level up.
PROJECT_FIELDS = frozenset({
    "repo", "cwd", "mode", "creation_mode", "issues", "actions", "roles",
    "at_mode", "credentials", "max_active_writers",
    # ProjectSpec inputs.
    "rules_root", "source", "credential", "model_profile", "agent_runtime",
})


class AllowlistError(ValueError):
    pass


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise AllowlistError(message)


def _string_list(value, key: str) -> list[str]:
    _require(isinstance(value, list), f"{key} must be a list of strings")
    out = []
    for item in value:
        _require(isinstance(item, str) and item.strip(),
                 f"{key} must contain non-empty strings")
        out.append(item.strip())
    return out


def validate(data) -> dict:
    """Return a normalized copy of ``data`` or raise :class:`AllowlistError`."""
    _require(isinstance(data, dict), "allowlist root must be a JSON object")
    _require(data.get("schema_version") == SCHEMA_VERSION,
             f"schema_version must be {SCHEMA_VERSION}")

    defaults = data.get("defaults") or {}
    _require(isinstance(defaults, dict), "defaults must be an object")
    default_mode = defaults.get("mode", "observe")
    _require(default_mode in MODES, f"defaults.mode must be one of {MODES}")
    default_creation = defaults.get("creation_mode", "pm_created")
    if default_creation not in CREATION_MODES:
        raise AllowlistError(
            f"defaults.creation_mode {default_creation!r} is forbidden: only "
            "'pm_created' is accepted (session creation needs an explicit "
            "approval that M0 does not grant)")

    projects = data.get("projects")
    _require(isinstance(projects, dict), "projects must be an object")
    normalized = {"schema_version": SCHEMA_VERSION,
                  "defaults": {"mode": default_mode,
                               "creation_mode": default_creation},
                  "projects": {}}

    for name, raw in projects.items():
        normalized["projects"][name.strip()] = _project(name, raw,
                                                        default_mode, default_creation)
    return normalized


def _project(name: str, raw, default_mode: str, default_creation: str) -> dict:
    """One normalised entry. Raises :class:`AllowlistError` naming the project."""
    _require(isinstance(name, str) and name.strip(),
             "each project key must be a non-empty string")
    _require(isinstance(raw, dict), f"project {name!r} must be an object")
    unknown = sorted(set(raw) - PROJECT_FIELDS - {k for k in raw
                                                  if str(k).startswith("_")})
    _require(not unknown,
             f"project {name!r}: unknown field(s) {unknown}; "
             f"known: {sorted(PROJECT_FIELDS)}")
    repo = raw.get("repo")
    _require(isinstance(repo, str) and repo.count("/") == 1
             and all(part.strip() for part in repo.split("/")),
             f"project {name!r}: repo must be 'owner/name'")
    cwd = raw.get("cwd")
    _require(isinstance(cwd, str) and cwd.strip(),
             f"project {name!r}: cwd must be a non-empty path string")
    mode = raw.get("mode", default_mode)
    _require(mode in MODES, f"project {name!r}: mode must be one of {MODES}")
    creation = raw.get("creation_mode", default_creation)
    if creation not in CREATION_MODES:
        raise AllowlistError(
            f"project {name!r}: creation_mode {creation!r} is forbidden: "
            "only 'pm_created' is accepted")
    issues = raw.get("issues", [])
    _require(isinstance(issues, list),
             f"project {name!r}: issues must be a list of integers")
    clean_issues = []
    for issue in issues:
        _require(isinstance(issue, int) and not isinstance(issue, bool)
                 and issue >= 1,
                 f"project {name!r}: issues must contain positive integers")
        clean_issues.append(int(issue))
    actions = raw.get("actions", list(DEFAULT_ACTIONS))
    clean_actions = _string_list(actions, f"project {name!r}: actions")
    for action in clean_actions:
        _require(action in ACTIONS,
                 f"project {name!r}: unknown action {action!r} "
                 f"(known: {sorted(ACTIONS)})")
    roles = raw.get("roles", ["worker", "qa"])
    clean_roles = _string_list(roles, f"project {name!r}: roles")
    at_mode = raw.get("at_mode", False)
    _require(isinstance(at_mode, bool),
             f"project {name!r}: at_mode must be a boolean")
    entry = {
        "repo": repo.strip(),
        "cwd": cwd.strip(),
        "mode": mode,
        "creation_mode": creation,
        "issues": sorted(set(clean_issues)),
        "actions": sorted(set(clean_actions)),
        "roles": clean_roles,
        "at_mode": at_mode,
    }
    git = _git_reference(name, raw)
    if git:
        # Only written when declared: an entry that says nothing about its
        # credential must serialize back byte-identically to what it read, or a
        # no-op save would rewrite every project in the deployment (#182 兼容).
        entry["credentials"] = {"git": git}
    entry.update(_spec_fields(name, raw))
    return entry


def _spec_fields(name: str, raw: dict) -> dict:
    """The ``ProjectSpec`` inputs, carried through and shape-checked here.

    ``allowlist_validate`` is the schema, so it refuses a wrong *shape* and
    :mod:`super_agent.project_spec` decides the *meaning* (anchoring, defaults,
    cross-project rules). Splitting them that way keeps one reader of each
    question: a second interpretation here is how the two answers drift apart.

    Absent fields stay absent, so a deployment that declares none serialises
    back byte-identically to what it read.
    """
    from . import project_spec

    out: dict = {}
    rules = raw.get("rules_root")
    if rules not in (None, ""):
        if isinstance(rules, dict):
            unknown = sorted(set(rules) - {"path", "anchor"})
            _require(not unknown,
                     f"project {name!r}: rules_root 只接受 path/anchor，实际多出 {unknown}")
            _require(isinstance(rules.get("path"), str) and rules["path"].strip(),
                     f"project {name!r}: rules_root.path 必须是非空字符串")
            anchor = rules.get("anchor", "cwd")
            _require(anchor in project_spec.ANCHORS,
                     f"project {name!r}: rules_root.anchor 只能是 {project_spec.ANCHORS}")
        else:
            _require(isinstance(rules, str) and rules.strip(),
                     f"project {name!r}: rules_root 必须是非空字符串或 {{path, anchor}}")
        out["rules_root"] = copy.deepcopy(rules)
    source = raw.get("source")
    if source not in (None, ""):
        if isinstance(source, dict):
            unknown = sorted(set(source) - {"provider", "options"})
            _require(not unknown,
                     f"project {name!r}: source 只接受 provider/options，实际多出 {unknown}")
            _require(isinstance(source.get("options", {}), dict),
                     f"project {name!r}: source.options 必须是对象")
        else:
            _require(isinstance(source, str) and source.strip(),
                     f"project {name!r}: source 必须是 provider 名或 {{provider, options}}")
        out["source"] = copy.deepcopy(source)
    for field in ("credential", "model_profile", "agent_runtime"):
        value = raw.get(field)
        if value in (None, ""):
            continue
        _require(isinstance(value, str) and value.strip(),
                 f"project {name!r}: {field} 必须是非空字符串")
        out[field] = value.strip()
    return out


def _git_reference(name: str, raw: dict) -> dict:
    """The project's ``credentials.git`` reference, validated; ``{}`` when absent.

    A **reference**, never a value: ``helper`` names a credential helper and
    ``ssh_key_path`` points at a key file. The issue's boundary is 「不代管 SSH 私钥
    内容，只登记路径」, and the check that enforces it lives in
    :mod:`super_agent.credential_ref` so the reader and the schema cannot disagree.
    """
    block = None
    credentials = raw.get("credentials")
    if isinstance(credentials, dict):
        block = credentials.get("git")
    problem = credential_ref.git_problem(block)
    _require(not problem, f"project {name!r}: {problem}")
    return credential_ref.git_reference(block)


__all__ = [
    "ACTIONS",
    "CREATION_ACTIONS",
    "CREATION_MODES",
    "DEFAULT_ACTIONS",
    "MODES",
    "OVERLAY_FIELDS",
    "PROJECT_FIELDS",
    "SCHEMA_VERSION",
    "AllowlistError",
    "validate",
]
