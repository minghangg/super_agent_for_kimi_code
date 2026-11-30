"""Projection: this deployment's answers, mapped onto the keys ``config`` declares.

Why this module exists (#81 里程碑 1)
------------------------------------
``agent_config.overrides()`` and its two ``describe`` views are not loader work.
The loader answers "which layer supplied a value"; this module decides **what
the engine should be told** -- which declared keys get filled, which stay out so
a ``--config`` file keeps its own value, and which of them may appear in a
report. Those are the rules that broke twice (#98 P0-1, P0-2), so they get their
own subject and their own tests.

The dependency direction is explicit: this module takes the loader module as a
parameter, and ``agent_config`` passes itself in at call time. Importing
``agent_config`` here would be a cycle, and a cycle between a loader and its own
projection makes import order load-bearing.

Neither view ever emits a token *value*. ``describe_redacted`` names the source
(env variable name, or the file with the workbench prefix stripped) and nothing
else.
"""
from __future__ import annotations

from pathlib import Path


def overrides(src) -> dict:
    """The overrides dict for ``config.load(overrides=...)``; ``src`` is the loader.

    Only keys ``config`` declares are mapped: an undeclared key would bypass
    ``config.validate`` and become a second source of truth.

    ``engine.session_state_dir`` is derived when ``paths.state_dir`` is not
    configured -- the **only** fallback in the package, because a second one is
    how two answers start disagreeing about one file. The derived value is
    absolute (``<checkout>/data``): a relative one moves with the process's
    working directory, so the same command run from two places wrote two
    ledgers (#98 P0-1).
    """
    from . import config as config_mod

    out: dict = {}
    state = src.state_dir()
    session_root = state or str(
        (src.CHECKOUT / str(config_mod.DEFAULTS.get("state_dir") or "data")).resolve())
    if state:
        out["state_dir"] = state
    engine_state = src.engine_state_dir()
    if engine_state:
        out["state_dir"] = engine_state
    # ``paths`` is a declared section, so mapping it here goes through
    # ``config.validate`` like every other key. Only a value that resolves is
    # mapped: the merge is **last**, so ``""`` would replace a ``--config``
    # file's own value (#98 P0-2, one section over).
    penv = src.project_env_dir()
    if penv:
        out.setdefault("paths", {})["project_env_dir"] = penv
    engine: dict = {}
    if session_root:
        engine["session_state_dir"] = session_root
    profiles = src.model_profiles_file()
    if profiles:
        engine["model_profiles_path"] = profiles
    allow = src.allowlist_file()
    if allow:
        engine["project_allowlist"] = allow
    console = src.dispatch_console()
    if console:
        engine.setdefault("dispatch", {})["console"] = console
    # #147: the neutral name. The old key is the same fact under our previous
    # workbench's name; mapping it into the report is how a page comes to print a
    # word a new deployment has no reason to know. It stays readable from the
    # file (a --config file keeps its own value; nothing here removes or
    # rewrites a declared key), but it is no longer what this projection emits.
    # The value comes from the loader's own entry point, so the ordering lives
    # in one place rather than being repeated here.
    root = src.lwa_root()
    if root:
        engine["workbench_root"] = root
    # #140 QA 7222834246: a top-level key, mapped at the top level. Every
    # reader builds its cfg from this dict, so leaving it out made the declared
    # pre-migration root invisible to all of them.
    legacy = src.legacy_state_dir()
    if legacy:
        out["legacy_state_dir"] = legacy
    archive = src.session_archive_cmd()
    if archive:
        engine["session_archive_cmd"] = archive
    supervisor_sid = str(src.get("engine.supervisor_sid") or "").strip()
    if supervisor_sid:
        engine["supervisor_sid"] = supervisor_sid
    supervisor_keys = src.get("engine.supervisor_keys")
    if isinstance(supervisor_keys, list):
        engine["supervisor_keys"] = supervisor_keys
    char = src.charter_root()
    if char:
        engine["charter_root"] = char
    if engine:
        out["engine"] = engine
    table = src.projects()
    if table:
        out.setdefault("github", {})["projects"] = table
    pfile = src.projects_file()
    if pfile:
        out.setdefault("github", {})["projects_file"] = pfile
    return out


def describe(src, *, doc=None, config_path=None, root=None) -> dict:
    """A printable summary for ``doctor``-style checks. Never includes a secret.

    ``schema_version`` and ``revision`` are reported as ``None``/``""`` rather
    than omitted: a reader that cannot tell "not declared" from "not supported"
    would guess, and the two mean different things.

    Passing ``doc`` switches **every** field to that document (QA 7245728744
    P0-2). Half-switching was the bug: the first version read only
    ``config_path``/``schema_version``/``revision`` from the argument and left
    six fields on ``src``'s ambient readers, so one ``inspect(<other root>)``
    response carried two contradictory answers — ``evidence.projects=1`` from the
    inspected root and ``redacted.projects=2`` from the running deployment.
    """
    path = src.config_path() if config_path is None else Path(config_path)
    if doc is None:
        # Ambient: ask the loader, so the environment layer and every other
        # resolution rule stay the one implementation. Filling this from the
        # file alone would silently drop ``$SAFKC_*`` overrides from the report.
        ambient = True
        doc = src.load()
    else:
        ambient = False
    values = _ambient_values(src) if ambient else _from_doc(doc, path, root=root)
    return {
        "config_path": str(path),
        "exists": path.is_file(),
        "schema_version": doc.get("schema_version"),
        "revision": src.revision_of(path),
        "state_dir": values["state_dir"] or "(未配置，派生 config.DEFAULTS.state_dir)",
        "engine_state_dir": values["engine_state_dir"] or "(未配置，复用 state_dir)",
        "sessions_dir": values["sessions_dir"] or "(未配置，回落 super_agent.paths)",
        "project_env_dir": values["project_env_dir"] or "(未配置)",
        "projects": values["projects"],
        "projects_file": values["projects_file"] or "(未配置)",
        "charter_root": values["charter_root"] or "(未配置)",
    }


def _from_doc(doc: dict, config_path, *, root=None) -> dict:
    """The six declared values, read from **this** document and its own anchor.

    Same rules ``agent_config`` applies to its cached mapping -- ``declared`` for
    a path used verbatim, ``anchored`` for a directory -- only applied to ``doc``
    instead of to whichever file this process happened to load. One rule, two
    inputs; the alternative was a second resolution chain, which is what P0-2
    was.
    """
    from . import config_paths as path_rules

    github = (doc.get("github") or {}) if isinstance(doc, dict) else {}
    paths_cfg = (doc.get("paths") or {}) if isinstance(doc, dict) else {}
    engine = (doc.get("engine") or {}) if isinstance(doc, dict) else {}
    charter = (doc.get("charter") or {}) if isinstance(doc, dict) else {}
    anchor = _anchor_for(config_path, root)
    table = github.get("projects") or {}
    if not isinstance(table, dict):
        table = {}
    return {
        "state_dir": _anchored(paths_cfg.get("state_dir"), anchor, root),
        "engine_state_dir": _anchored(
            paths_cfg.get("engine_state_dir"), anchor, root),
        "sessions_dir": path_rules.declared(paths_cfg.get("sessions_dir")),
        "project_env_dir": _anchored(
            paths_cfg.get("project_env_dir"), anchor, root),
        "projects": len({str(k).lower(): v for k, v in table.items()
                         if str(v).strip()}),
        "projects_file": path_rules.declared(github.get("projects_file")),
        "charter_root": path_rules.declared(charter.get("root")
                                            or engine.get("charter_root")),
        "token_env": str(github.get("token_env") or "").strip(),
        "token_file": path_rules.declared(github.get("token_file")),
    }


def _anchored(raw, anchor, root):
    """One value, anchored per **its own** spelling (see ``workbench_root``).

    A pre-#81 ``new_workbench/...`` value keeps resolving against the checkout
    even when the document that declares it lives inside another workbench; every
    other relative value resolves at ``anchor``. Delegating keeps this report on
    the same rule as ``agent_config.state_dir()`` — two spellings of "where does
    this path point" is the defect that produced this round's P0.
    """
    from . import config_paths as path_rules
    from . import workbench_root

    resolved_anchor = workbench_root.anchor_for_value(
        raw, config_path=None, root=root or anchor)
    return path_rules.anchored(raw, resolved_anchor)


def _ambient_values(src) -> dict:
    """The six declared values as the loader answers them for this process.

    Kept as a separate branch on purpose: the environment layer
    (``agent_config.ENV``) applies only to the ambient deployment, and a
    document read from elsewhere has no environment to consult. Collapsing the
    two would either drop those overrides from ``doctor`` or invent an
    environment for a root nobody configured.
    """
    return {
        "state_dir": src.state_dir(),
        "engine_state_dir": src.engine_state_dir(),
        "sessions_dir": src.sessions_dir(),
        "project_env_dir": src.project_env_dir(),
        "projects": len(src.projects()),
        "projects_file": src.projects_file(),
        "charter_root": src.charter_root(),
        "token_env": src.token_source()[0],
        "token_file": src.token_source()[1],
    }


def _anchor_for(config_path, root):
    """``root`` when given, else the root this private file structurally sits in."""
    from . import workbench_root

    return workbench_root.anchor(config_path, root=root)


#: Keys ``describe_redacted`` rewrites. Every one is a path this deployment
#: declared, so every one carries the workbench root the page must not print.
REDACTED_KEYS = ("config_path", "state_dir", "engine_state_dir", "sessions_dir",
                 "project_env_dir", "projects_file", "charter_root")


def describe_redacted(src, *, doc=None, config_path=None, root=None) -> dict:
    """``describe()`` with every path made relative to the workbench root.

    Two callers need the same answer and differ only in audience: ``doctor``
    prints absolute paths for the operator sitting at that machine, while a page
    or a support bundle carries this form. It is **structural** -- strip the
    root prefix, name the credential *source* rather than its file -- so no
    value is ever pattern-matched against a guess about what a secret looks like.

    ``root`` is the root to strip against; ``None`` asks ``src`` (the ambient
    deployment). A caller inspecting a second root passes it explicitly, for the
    same reason as ``doc`` in :func:`describe`.
    """
    out = describe(src, doc=doc, config_path=config_path, root=root)
    if root is None:
        root = _anchor_for(config_path if config_path is not None else src.config_path(), None)
        try:
            root, _source = src.root()
        except src.WorkbenchRootMissing:
            pass
    docs = _from_doc(doc, config_path, root=root) if doc is not None else None
    for key in REDACTED_KEYS:
        out[key] = _redacted(out.get(key), root)
    if docs is not None:
        out["token_env"] = docs["token_env"]
        out["token_file"] = _redacted(docs["token_file"], root) if docs["token_file"] else "(未配置)"
    else:
        env_name, token_file = src.token_source()
        out["token_env"] = env_name
        out["token_file"] = _redacted(token_file, root) if token_file else "(未配置)"
    return out


def _redacted(value, root) -> str:
    """Drop the root prefix; keep the shape a reader can act on."""
    text = str(value or "")
    if not text or text.startswith("(") or root is None:
        return text
    try:
        return str(Path(text).resolve().relative_to(root))
    except ValueError:
        return text


__all__ = ["REDACTED_KEYS", "describe", "describe_redacted", "overrides"]
