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
    lwa = src.lwa_root()
    if lwa:
        engine["lwa_root"] = lwa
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


def describe(src, *, doc=None, config_path=None) -> dict:
    """A printable summary for ``doctor``-style checks. Never includes a secret.

    ``schema_version`` and ``revision`` are reported as ``None``/``""`` rather
    than omitted: a reader that cannot tell "not declared" from "not supported"
    would guess, and the two mean different things.

    ``doc`` and ``config_path`` let a caller describe **another** root (the
    workbench service inspects roots it was handed). Reading them from ``src``
    unconditionally would make the answer always describe the ambient
    deployment - measured: inspecting a second workbench reported this one.
    """
    if doc is None:
        doc = src.load()
    path = src.config_path() if config_path is None else Path(config_path)
    return {
        "config_path": str(path),
        "exists": path.is_file(),
        "schema_version": doc.get("schema_version"),
        "revision": src.revision_of(path),
        "state_dir": src.state_dir() or "(未配置，派生 config.DEFAULTS.state_dir)",
        "engine_state_dir": src.engine_state_dir() or "(未配置，复用 state_dir)",
        "sessions_dir": src.sessions_dir() or "(未配置，回落 super_agent.paths)",
        "project_env_dir": src.project_env_dir() or "(未配置)",
        "projects": len(src.projects()),
        "projects_file": src.projects_file() or "(未配置)",
        "charter_root": src.charter_root() or "(未配置)",
    }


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
    out = describe(src, doc=doc, config_path=config_path)
    if root is None:
        try:
            root, _source = src.root()
        except src.WorkbenchRootMissing:
            root = None
    for key in REDACTED_KEYS:
        out[key] = _redacted(out.get(key), root)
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
