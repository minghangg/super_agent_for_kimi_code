"""What ``Engine.__init__`` assembles: settings, projects, archive state.

Why this module exists (P4-7): the constructor carried three jobs that are not
"the engine". It parsed the ``cfg`` slice into plain values, it decided whether
a project allowlist exists and where that allowlist's last-good cache lives,
and it wired the archive state to the engine's readers. Each one is a function
over plain arguments here, so it can be tested without an engine and the
constructor reads as the short assembly it is.

Three rules moved with the code and must not change:

* **``mode`` decides the switch.** ``dispatch_enabled`` is False in observe
  mode and True otherwise. It is a machine-checkable attribute, not a
  recomputed property: a test flips it to prove the external-action counter is
  not hard-wired to 0.
* **The project allowlist is optional.** An injected gate wins over the
  config; no configured path means no gate (``None``, which
  ``allowlist_allows`` reads as "no project allowlist configured"). The
  last-good cache belongs to **run state**, so it sits under the store root,
  not next to the tracked config file. The root is asked for lazily, because a
  test store may refuse every attribute when no path is configured.
* **Every archive reader is resolved at call time.** ``ArchivedState`` keeps
  the callables it is handed, so a test that replaces
  ``engine._archived_stream``, ``engine._session_api`` or
  ``engine.archived_crosscheck`` after construction still changes the answer.
  Passing the bound method ``self._archived_stream`` would snapshot it at
  construction instead, and the replacement would be silently ignored.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..allowlist import ProjectAllowlist
from . import fault_report as fault_report_mod
from . import source_faults as source_faults_mod
from .archived_state import ArchivedState

OBSERVE = "observe"

#: Where the project allowlist's last-known-good copy lives under the store
#: root. One definition, because ``doctor`` and a restart both read it.
CACHE_NAME = "allowlist.last-good"

#: Escalation markers when the config declares none. A fresh list is built per
#: engine, so one engine lowering its markers cannot change another's.
DEFAULT_MARKERS = ("[decision]", "[blocked]")


@dataclass(frozen=True)
class EngineSettings:
    """The ``cfg`` values the engine reads directly, parsed once."""

    mode: str
    dispatch_enabled: bool
    role: str
    allowlist: set
    cooldown_s: float
    markers: list
    creation_mode: str
    archived_crosscheck: bool


#: Every round-scoped / once-per-process helper state, with its initial value.
#: One table, because ``__init__`` assigning them one by one is what made the
#: constructor the longest method in the file. Order is irrelevant here: none
#: of these reads another during construction.
INITIAL_STATE = {
    "_recovered": False,
    "last_successful_action_at": None,
    "last_loop_at": None,
    "degraded": False,
    "_assignments_error": "",
    "_stream_error": "",
    "_index_error": "",
    "_active_assignments_last": 0,
    "_index_skip_logged": False,
    "_undecidable_logged": set,
    "_sup_notice_logged": set,
    "_pm_pending": set,
    "_release_key_missed": set,
    "_session_state_cache": None,
    "_session_map_cache": None,
    "_round_state": None,
}


def apply_state(engine) -> None:
    """Assign :data:`INITIAL_STATE` onto ``engine``.

    A ``set`` in the table means a **fresh set per engine** - two engines must
    never share one memo, and a shared mutable default would make the first
    caller's writes visible to the second.
    """
    for name, value in INITIAL_STATE.items():
        setattr(engine, name, value() if value is set else value)


def apply_settings(engine, settings: EngineSettings) -> None:
    """Copy the parsed ``cfg`` values onto ``engine`` as plain attributes.

    Plain attributes, not properties: a test flips ``engine.dispatch_enabled``
    or lowers ``engine.markers`` after construction and expects the next call
    to see it.
    """
    engine.mode = settings.mode
    engine.dispatch_enabled = settings.dispatch_enabled
    engine.role = settings.role
    engine.allowlist = settings.allowlist
    engine.cooldown_s = settings.cooldown_s
    engine.markers = settings.markers
    engine.creation_mode = settings.creation_mode
    engine.archived_crosscheck = settings.archived_crosscheck


def archived_hooks(engine, session_api_of) -> ArchivedHooks:
    """The late-bound readers for ``ArchivedState``, resolved per question.

    ``session_api_of(engine)`` is passed in rather than imported: it is
    :func:`engine_parts.archive.session_api_of`, and keeping it a parameter
    stops this module from reaching back into the engine's seams.
    """
    return ArchivedHooks(
        stream=lambda: engine._archived_stream(),
        session_api=lambda: session_api_of(engine),
        log=lambda: engine.store.log_event,
        crosscheck=lambda: bool(getattr(engine, "archived_crosscheck", True)),
        events_path=lambda: engine.store.events_path)


def read_settings(cfg: dict) -> EngineSettings:
    """Parse ``cfg`` into :class:`EngineSettings`.

    ``archived_crosscheck`` keeps the original test: only a literal ``False``
    turns it off (``is not False``), so an unset or non-boolean value leaves the
    server check on. The ask exists because an API-side archive writes no
    ``session.archived`` row, and the stream alone cannot tell that a session is
    closed; off means stream-only (the historical behaviour).
    """
    mode = str(cfg.get("mode") or OBSERVE)
    engine_cfg = cfg.get("engine") or {}
    return EngineSettings(
        mode=mode,
        # Machine-checkable switch: observe => always False.
        dispatch_enabled=mode != OBSERVE,
        role=str(cfg.get("role") or ""),
        # Event-type allowlist. The project/issue/action allowlist is the other
        # dimension and lives in ``Engine.projects`` (see super_agent.allowlist).
        allowlist=set(engine_cfg.get("allowlist") or []),
        cooldown_s=float(engine_cfg.get("cooldown_s") or 0),
        markers=[s.lower() for s in
                 (engine_cfg.get("escalation_markers") or list(DEFAULT_MARKERS))],
        creation_mode=str(engine_cfg.get("creation_mode") or "pm_created"),
        archived_crosscheck=engine_cfg.get("archived_crosscheck") is not False)


def build_projects(injected, engine_cfg: dict, *, store_root: Callable[[], Path]):
    """The project allowlist: injected, loaded from config, or ``None``.

    ``store_root`` is a zero-argument callable because the cache location is
    only asked for when a path is configured. Reading it eagerly would make
    every construction touch the store, which a deployment may build before the
    store is reachable.
    """
    if injected is not None:
        return injected
    path = str(engine_cfg.get("project_allowlist") or "").strip()
    if not path:
        return None
    return ProjectAllowlist(path, cache_path=Path(store_root()) / CACHE_NAME)


@dataclass(frozen=True)
class ArchivedHooks:
    """The late-bound readers ``ArchivedState`` calls.

    ``session_api`` returns the console object (not a session info dict): the
    adapter below resolves it per question, so an injected ``engine.session_api``
    set after construction is what runs.
    """

    stream: Callable[[], tuple]
    session_api: Callable[[], object]
    log: Callable
    crosscheck: Callable[[], bool]
    events_path: Callable
    fault_line: Callable = fault_report_mod.one_line
    fault_fatal: Callable = source_faults_mod.is_fatal


def build_archived_state(hooks: ArchivedHooks) -> ArchivedState:
    """Wire one :class:`ArchivedState` from the engine's call-time readers.

    Nothing is called here: construction must not touch the store or the
    network, and each question is answered when it is asked.
    """
    return ArchivedState(
        stream=hooks.stream,
        session_info=lambda sid: hooks.session_api().session_info(sid),
        log=hooks.log,
        crosscheck=hooks.crosscheck,
        fault_line=hooks.fault_line,
        fault_fatal=hooks.fault_fatal,
        events_path=hooks.events_path)


__all__ = ["CACHE_NAME", "DEFAULT_MARKERS", "INITIAL_STATE", "OBSERVE",
           "ArchivedHooks", "EngineSettings", "apply_settings", "apply_state",
           "archived_hooks", "build_archived_state", "build_projects",
           "read_settings"]
