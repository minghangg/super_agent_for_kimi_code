"""The one loader for private deployment values (#98).

This module is the **only** place that reads a private value: a project table,
a token file, a session root, a charter root. Nothing else in the package may
hard-code one, and nothing else may add a second resolution chain.

Three layers, in order, and the result is an *overrides dict* -- not a second
config system:

1. environment variables, one per key (see ``ENV`` below);
2. ``<checkout>/new_workbench/config/agent.json`` -- private, untracked, absent
   in a fresh clone. ``$SAFKC_AGENT_CONFIG`` names the file directly instead;
3. the public defaults in :mod:`super_agent.config` plus the neutral built-ins
   in this module.

``overrides()`` is handed to ``config.load(overrides=...)`` by the caller, so
every key ends up with exactly one answer, and ``config.validate`` stays the one
gate that accepts or rejects it (``ConfigError`` -> rc=2 at the CLI entry).

Two kinds of "missing" are deliberately different, and the distinction is the
whole reason this module exists:

* the file (or its directory) does not exist -> an empty mapping; a fresh
  clone is a legitimate state (#98 counter-example 4);
* the file exists but is not a JSON object -> :class:`AgentConfigError`, which
  every entry point turns into rc=2 **with the path printed** (counter-example
  5). Silently treating a corrupt file as "not configured" would run a
  deployment on defaults nobody chose.

Importing this module reads nothing: :func:`load` reads on first call and
caches the result. That keeps "import has no side effects" true for the whole
package and keeps the tests offline.

Note on ``paths.state_dir``: it is the session-ledger root and the default
engine root. ``paths.engine_state_dir`` may override only the engine/AT
artifact root; both must then stay explicit. The derived fallback is
``config.DEFAULTS["state_dir"]`` resolved against this checkout, so the value
does not move with the process working directory. That absolute path is still a
**known degradation**: the close guard reads the workbench's ``state/ledger``
and cannot see a ledger under this checkout's ``data/``.

Note on ``github.allowlist_file``: it has **no** default here. A public
placeholder path is not a private fact -- as a default, :func:`overrides`
overwrote a ``--config`` file's own ``engine.project_allowlist`` on every run
(overrides merge last). Unconfigured means inject nothing, and the caller's own
fallback decides (``cli._repo_allowlist``, ``issue_cli._allowlist_path``).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import agent_config_keys as _keys
from . import agent_config_roots as _roots
from . import agent_config_view as _view
from . import charter_map as _charter_map
from . import config_paths as path_rules
from . import workbench_root as _workbench_root
from .config import ConfigError

CHECKOUT = Path(__file__).resolve().parents[1]
CONFIG_REL = ("new_workbench", "config", "agent.json")
ENV_FILE = "SAFKC_AGENT_CONFIG"

#: ``$SAFKC_WORKBENCH`` and the workbench root rules live in
#: :mod:`super_agent.workbench_root` (#81 里程碑 1); re-exported so a caller that
#: already imports this module keeps one import. It is **not** a second config
#: layer: the file under the root is still ``agent.json``, read by :func:`load`,
#: and the root only answers "where is this deployment".
WORKBENCH_ENV = _workbench_root.WORKBENCH_ENV

#: The private-file schema this checkout knows how to read. A file declaring any
#: other value is refused instead of being interpreted under the wrong rules.
SCHEMA_VERSION = _workbench_root.SCHEMA_VERSION

#: Built-in session-name prefix → charter file (ISS-95). The table and its merge
#: rule live in :mod:`super_agent.charter_map` (#81 里程碑 1); re-exported here so
#: ``agent_config.DEFAULT_CHARTER_MAP`` and ``agent_config.charter_map()`` keep
#: answering for every existing caller.
DEFAULT_CHARTER_MAP = _charter_map.DEFAULT_CHARTER_MAP

#: The two tables above live in :mod:`super_agent.agent_config_keys` (#81
#: 里程碑 1): data, not behaviour, and re-exported so every existing caller
#: (and ``tests/test_token_env_collision.py``) keeps reading them from here.
ENV = _keys.ENV
DEFAULTS = _keys.DEFAULTS

# ``env`` names for the two GitHub token layers: the variable to read the value
# from, and the file to read it out of. Kept out of ``ENV`` because a token is
# never merged into a config dict -- ``issue_cli`` asks for it when it needs it.
TOKEN_ENV = "github.token_env"
TOKEN_FILE = "github.token_file"

#: The pre-#147 key name for the workbench root. Read only as a fallback and only
#: through :func:`lwa_root` / :func:`root`, which say WARN when it answers; the
#: string lives here because this is the one module allowed to name a private key.
_LEGACY_ROOT_KEY = "engine.lwa_root"


class AgentConfigError(ConfigError):
    """The private config exists but cannot be used; the path is in the message.

    A ``config.ConfigError`` so the one handler at the CLI entry
    (``except config_mod.ConfigError -> rc=2``) covers it without a second
    exception type at every entry point.
    """


#: Re-exported: the root refusal is a ``ConfigError`` too, so every entry point
#: already turns it into rc=2 with the message intact. Defined in
#: :mod:`super_agent.workbench_root`, where the rule lives.
WorkbenchRootMissing = _workbench_root.WorkbenchRootMissing


_CACHE: dict | None = None
_CACHE_PATH: str | None = None

#: One-root derivation (#P1-1) lives in :mod:`super_agent.agent_config_roots`:
#: the private file, the allowlist and the runtime under a named root, plus the
#: per-command ``--root``. Re-exported so callers keep one import face.
set_root_override = _roots.set_root_override


def root_for_defaults():
    return _roots.root_for_defaults(_shared_root())


def config_path() -> Path:
    """The private file this checkout would read (see :mod:`agent_config_roots`)."""
    return _roots.config_path(ENV_FILE, CHECKOUT, CONFIG_REL, _shared_root())


def _read(path: Path) -> dict:
    """Parse the file. Absent -> ``{}``; existing but unusable -> raise."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise AgentConfigError(f"读不出 {path}：{type(exc).__name__}: {exc}") from None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise AgentConfigError(f"{path} 不是合法 JSON：{exc}") from None
    if not isinstance(data, dict):
        raise AgentConfigError(
            f"{path} 顶层应是 JSON 对象，实际是 {type(data).__name__}")
    return data


def _checked(data: dict, target: Path) -> dict:
    """The document after the agent validator; warnings go to stderr once."""
    from . import agent_config_validation as validation
    from . import workbench_root_declared as declared_mod

    if not target.is_file():
        return data
    report = validation.validate(data, path=target)
    if not report["ok"]:
        raise AgentConfigError("；".join(report["errors"]))
    for line in validation.warning_lines(report):
        declared_mod.say_once(line)
    return data


def peek(path: Path | str) -> dict:
    """Read one private file **without** touching the cached mapping.

    ``load`` caches by path, and that is right for a process that has exactly
    one deployment. A service that inspects *another* root must not leave this
    process answering from that root afterwards: measured, ``inspect(<other>)``
    followed by ``overrides()`` described the inspected workbench instead of
    this one. Absent still answers ``{}``; corrupt still raises, because a caller
    that asked about one file deserves that file's error.
    """
    target = Path(path).resolve()
    return _checked(_read(target), target)


def load(path: Path | str | None = None, *, refresh: bool = False) -> dict:
    """The raw private mapping (dotted keys, ``{}`` for a missing file).

    Cached after the first read. ``refresh=True`` re-reads -- the CLI does that
    once per process so a long-lived caller is not stuck with a stale table.
    """
    global _CACHE, _CACHE_PATH
    target = Path(path).resolve() if path is not None else config_path()
    key = str(target)
    if _CACHE is not None and not refresh and _CACHE_PATH == key:
        return _CACHE
    data = _checked(_read(target), target)
    _CACHE = data
    _CACHE_PATH = key
    return _CACHE


def get(dotted: str, default=None, *, path: Path | str | None = None):
    """One value: environment first, then the file, then ``DEFAULTS``."""
    env_name = ENV.get(dotted)
    if env_name:
        raw = (os.environ.get(env_name) or "").strip()
        if raw:
            return os.path.expanduser(raw)
    # ``a.b`` walks two levels; a bare ``a`` is a top-level key. Splitting on a
    # missing dot used to leave ``leaf == ""``, so ``node.get("")`` answered
    # ``None`` and a top-level key was unreadable no matter what the file said
    # (#140 QA 7222834246: that is why ``legacy_state_dir`` never arrived).
    node = load(path)
    for part in dotted.split("."):
        if not isinstance(node, dict):
            node = None
            break
        node = node.get(part)
    if node is not None:
        return node
    return DEFAULTS.get(dotted, default)


def projects_file() -> str:
    """The project table file, or ``""`` when neither layer configures one."""
    return path_rules.declared(get("github.projects_file"))


def projects() -> dict:
    """The inline project table (``name -> owner/repo``); ``{}`` when unset."""
    table = get("github.projects") or {}
    if not isinstance(table, dict):
        return {}
    return {str(k).lower(): str(v) for k, v in table.items() if str(v).strip()}


def token_source() -> tuple[str, str]:
    """``(env name, file path)`` for the GitHub token. Values are never printed."""
    env_name = str(get("github.token_env") or "GITHUB_TOKEN").strip()
    return env_name, path_rules.declared(get("github.token_file"))


def allowlist_file() -> str:
    """The allowlist: declared key/env first, then ``<root>/allowlist.json`` (#P1-1)."""
    declared = path_rules.declared(get("github.allowlist_file"))
    return _roots.allowlist_file(declared, root_for_defaults())


#: The neutral key name comes from :mod:`super_agent.workbench_root_declared`,
#: where the whole declared-layer rule lives (#147 QA round 2 P0-2): keeping it
#: here pushed this module past the 300 logic lines the gate refuses, and that
#: module was already the home of "one ordering, one set of sentences".
WORKBENCH_KEY = _workbench_root.WORKBENCH_KEY
WORKBENCH_KEY_NAMES = (WORKBENCH_KEY, _LEGACY_ROOT_KEY)

#: The pair as declared, through this module's own ``get`` — the private name
#: stays here, the rule that orders the two lives next door. A public function
#: because ``workbench_service`` needs the pair to pass to ``inspect``'s chain
#: (QA 7276291136 P1).
workbench_keys = _workbench_root.declared_keys_of(get, _LEGACY_ROOT_KEY)


def root() -> tuple[Path, str]:
    """``(workbench root, source)``; the rule lives in ``workbench_root``.

    ``source`` is ``argument``/``env``/``legacy``/``inferred``. A deployment that
    has not migrated answers ``legacy`` (#147), which is how a caller printing the
    source can say why the environment is not the one being used.
    """
    return _workbench_root.resolve_of(get, _LEGACY_ROOT_KEY)


def _shared_root() -> Path | None:
    """``$SAFKC_WORKBENCH`` when it is set — the deployment's explicit answer."""
    return _workbench_root.normalize(os.environ.get(WORKBENCH_ENV)) or None


def anchor(raw=None, *, checkout=None) -> Path:
    """The directory a **relative** declared path resolves against.

    The rule and why ``checkout`` is a parameter live in
    :mod:`super_agent.workbench_root` (QA 7246069904, 7246370935 P1-A): a
    pre-#81 value anchors at the checkout, a fresh workbench's at itself.
    """
    shared = _shared_root()
    return _workbench_root.anchor_for_value(
        raw, config_path=config_path(), root=shared or None, checkout=checkout)


def schema_problem(doc) -> str:
    """Why ``doc`` cannot be declared :data:`SCHEMA_VERSION`; ``""`` means fine."""
    return _workbench_root.schema_problem(doc)


def revision_of(path) -> str:
    """The file's revision, or ``""`` when the file does not exist."""
    return _workbench_root.revision(path)


def state_dir(*, checkout=None) -> str:
    """The declared session/state root; unset, ``<root>/data`` (#P1-1)."""
    raw = get("paths.state_dir")
    if raw:
        return path_rules.anchored(raw, anchor(raw, checkout=checkout))
    return _roots.state_dir(root_for_defaults())


def engine_state_dir(*, checkout=None) -> str:
    """The engine/AT artifact root, independent of the session ledger root."""
    raw = get("paths.engine_state_dir")
    return path_rules.anchored(raw, anchor(raw, checkout=checkout))


def project_env_dir(*, checkout=None) -> str:
    """The declared project-environment directory, anchored by its own value."""
    raw = get("paths.project_env_dir")
    return path_rules.anchored(raw, anchor(raw, checkout=checkout))


def sessions_dir() -> str:
    return path_rules.declared(get("paths.sessions_dir"))


def quota_config() -> str:
    return path_rules.declared(get("quota.config_file"))


def quota_cores_dir() -> str:
    return path_rules.declared(get("quota.cores_dir"))


def model_profiles_file() -> str:
    return path_rules.declared(get("models.profiles_file"))


def charter_root() -> str:
    return path_rules.declared(get("charter.root"))


def lwa_root() -> str:
    """The workbench root, ``$SAFKC_WORKBENCH`` first -- or ``""`` when unset (#147).

    The ordering, both WARN sentences and when to speak live in
    :mod:`super_agent.workbench_root_declared`, so ``brief`` and ``autostart``
    cannot drift into three chains.
    """
    return _workbench_root.text_of(get, _LEGACY_ROOT_KEY)


def legacy_state_dir() -> str:
    """The declared pre-migration runtime root, or ``""`` (#140 QA 7222834246).

    Same shape as :func:`lwa_root`, and routed the same way: without the route
    ``at_serve`` could not learn that a legacy root was declared at all.
    """
    return path_rules.declared(get("legacy_state_dir"))


def charter_project_prefixes() -> tuple:
    table = get("charter.project_prefixes") or {}
    if not isinstance(table, dict):
        return ()
    return tuple((str(k).lower(), str(v)) for k, v in table.items() if str(v).strip())


def charter_map() -> tuple:
    """``(prefix, leaf)`` pairs, longest prefix first; see :mod:`charter_map`."""
    return _charter_map.merge(get("charter.map") or {})


def role_prefixes() -> dict:
    table = get("roles.prefixes") or {}
    if not isinstance(table, dict):
        return {}
    return {str(k): str(v) for k, v in table.items() if str(v).strip()}


def session_archive_cmd() -> str:
    """The ``close`` archive command, or ``""`` when no layer configures one.

    Empty means "inject nothing", not "inject the empty string": ``overrides()``
    is merged **last** in ``config.load``, so an empty entry here would replace a
    ``--config`` file's own ``engine.session_archive_cmd`` (the same shape as
    #98 P0-2). The public default stays in ``config.DEFAULTS`` -- the floor of
    the chain -- where it cannot outrank anyone.
    """
    return str(get("engine.session_archive_cmd") or "").strip()


def autostart_tasks() -> dict:
    """``{part: scheduled task name}`` -- ``{}`` when no layer configures one.

    The public floor is empty on purpose: a task name is a deployment fact, so
    callers treat an empty mapping as "not configured" and refuse (rc=2).
    """
    table = get("autostart.tasks") or {}
    if not isinstance(table, dict):
        return {}
    return {str(k): str(v) for k, v in table.items() if str(v).strip()}


def overrides() -> dict:
    """The overrides dict for ``config.load(overrides=...)``.

    The projection lives in :mod:`super_agent.agent_config_view` (#81 里程碑 1):
    it maps this module's answers onto the keys ``config`` declares, and that is
    a second subject with its own failure modes, not loader work. Re-exported so
    every caller keeps one import.
    """
    return _view.overrides(sys.modules[__name__])


def runtime_root_hint() -> str:
    """Where this deployment's runtime root would be — for the reverse inference.

    Same answer ``overrides()`` gives the engine (declared root, else
    ``config.DEFAULTS.state_dir`` under this checkout), computed without building
    a full cfg. It is a *hint*: the caller still has to find real evidence there,
    and a root with no ``events.jsonl`` is refused by the inference.
    """
    from . import config as config_mod

    declared = state_dir()
    if declared:
        return declared
    return str((CHECKOUT / str(config_mod.DEFAULTS.get("state_dir") or "data")).resolve())


def describe() -> dict:
    """A printable summary for ``doctor``-style checks; never a secret."""
    return _view.describe(sys.modules[__name__])


def describe_redacted() -> dict:
    """``describe()`` with paths relative to the workbench root."""
    return _view.describe_redacted(sys.modules[__name__])


def _reset_cache() -> None:
    """Drop the cached mapping (tests and ``--refresh`` style callers only)."""
    global _CACHE, _CACHE_PATH
    _CACHE = None
    _CACHE_PATH = None


#: Sorted per RUF022. Kept compact on purpose: `__all__` is a name list, not a
#: document, and writing one name per line added 23 lines of churn to a file the
#: line rule asked to shrink (QA 7246370935 P1-B).
__all__ = [ "DEFAULTS", "ENV", "SCHEMA_VERSION", "WORKBENCH_ENV",
           "AgentConfigError", "WorkbenchRootMissing", "allowlist_file",
           "anchor", "autostart_tasks", "charter_map",
           "charter_project_prefixes", "charter_root", "config_path",
           "describe", "describe_redacted",
           "engine_state_dir", "get", "load", "lwa_root",
           "model_profiles_file", "overrides", "project_env_dir", "projects",
           "projects_file", "quota_config", "quota_cores_dir", "revision_of",
           "role_prefixes", "root", "runtime_root_hint", "schema_problem",
           "sessions_dir", "state_dir", "token_source"]
