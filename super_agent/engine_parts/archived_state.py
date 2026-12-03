"""Round-scoped "is this sid archived?" state, as an object with its own fields.

Why this module exists
----------------------
Two questions decide whether a frame may be sent: *is this session archived?*
and *has this refusal already been logged?* Both live per round, both are read
from two sources (the lifecycle stream and the server), and both used to be
five attributes on ``Engine``. Moving them here is a split, not a rename: this
class holds **its own** state and takes its readers as constructor arguments,
so it can be tested without an engine and the engine can be shorter
(:mod:`super_agent.engine_parts` composition, no mixin - nothing here reaches
back into ``self._host``).

The rules it encodes, in order:

* the lifecycle stream is authoritative when it recorded the archive;
* ``POST /api/v1/sessions:archive`` writes no ``session.archived`` row, so a
  sid the stream still calls live is asked about **once per sid per round**;
* an unreadable stream or an unreachable server means **closed** (fail closed:
  a send into a closed session is worse than one refusal);
* the refusal event is written once per identity, remembered across rounds by
  reading the event log once per process.

Stream-only mode (``archived_crosscheck`` off) is honest about being
optimistic: it logs one ``engine.crosscheck_disabled`` row the first time it is
asked, because "the stream has no archive row" and "the session is live" are
otherwise the same answer.
"""
from __future__ import annotations

from . import archive as archive_mod


class ArchivedState:
    """Per-round archive answers, plus the once-per-identity refusal memory.

    ``stream`` returns ``(events, missing)`` - the caller owns the path and its
    fault handling. ``session_info`` is the server read. ``log`` is the event
    sink. None of them is called until the corresponding question is asked.
    """

    def __init__(self, *, stream, session_info, log, crosscheck=True,
                 fault_line=None, fault_fatal=None, events_path=None):
        self._stream = stream
        self._session_info = session_info
        # Callable or sink, resolved on use: constructing the engine must not
        # touch the store (a deployment may build one before the store is
        # reachable, and one test hands in a store that refuses every call).
        self._log = log
        # Callable or value: the deployment may flip the switch after
        # construction (a test does, and ``cli`` can), and the switch is read
        # at the moment the question is asked - not snapshotted here.
        self._crosscheck = crosscheck
        self._fault_line = fault_line or (lambda exc: repr(exc))
        self._fault_fatal = fault_fatal or (lambda exc: False)
        self._events_path = events_path
        self.snapshot: dict | None = None
        self.unreadable = False
        self.noted: set | None = None
        self.live: dict[str, bool] = {}
        self.crosscheck_off_logged = False
        self.fault = ""
        self.fatal = False

    def _emit(self, row: dict) -> None:
        """Write one event, through the sink or the callable that returns it."""
        log = self._log() if callable(self._log) else self._log
        if log is None:
            return
        log(row)

    def reset_round(self) -> None:
        """Forget the per-round answers; keep the per-process refusal memory."""
        self.snapshot = None
        self.unreadable = False
        self.live = {}
        self.fault = ""
        self.fatal = False

    def sid_archived(self, sid: str) -> bool:
        """``sid`` is archived. Unreadable state counts as archived."""
        if not sid:
            return False
        if self.snapshot is None:
            self.refresh()
        if self.unreadable:
            return True
        if self.snapshot.get(sid):
            return True
        return self.live_archived(sid)

    def refresh(self) -> dict:
        """One refresh per round of ``sid -> archived`` from the stream."""
        try:
            events, missing = self._stream()
        except Exception:  # noqa: BLE001  unreadable means "assume archived"
            events, missing = [], True
        cache, unreadable = archive_mod.from_stream(events, missing)
        self.snapshot = cache
        self.unreadable = unreadable
        return cache

    def live_archived(self, sid: str) -> bool:
        """Ask the server about one sid; cached for the round, fail-closed."""
        crosscheck = (self._crosscheck() if callable(self._crosscheck)
                      else bool(self._crosscheck))
        if not crosscheck:
            if not self.crosscheck_off_logged:
                self.crosscheck_off_logged = True
                self._emit({"type": "engine.crosscheck_disabled", "sid": sid,
                           "detail": "engine.archived_crosscheck is off: an archived "
                                     "sid that wrote no session.archived row is "
                                     "treated as live"})
            return False
        if sid in self.live:
            return self.live[sid]
        try:
            info = self._session_info(sid)
        except Exception as exc:  # noqa: BLE001  unreachable means "closed"
            self.live[sid] = True
            self.fault = self._fault_line(exc)
            self.fatal = bool(self._fault_fatal(exc))
            self._emit({"type": "assignment.archived_unreachable", "sid": sid,
                        "error": f"{type(exc).__name__}: {exc}"})
            return True
        if not isinstance(info, dict) or info.get("_err"):
            self.live[sid] = True
            self.fault = str((info or {}).get("_err") or "no session info")
            self._emit({"type": "assignment.archived_unreachable", "sid": sid,
                        "error": self.fault})
            return True
        self.live[sid] = bool(info.get("archived"))
        return self.live[sid]

    def note_refusal(self, sid: str, action: dict) -> None:
        """Write ``dispatch.archived_sid`` at most once per refusal identity.

        The refusal itself is unchanged and still happens every round: a route
        that comes back from ``restore`` must be able to deliver, so nothing is
        marked permanent here. What is bounded is the *event* - the check is
        cheap, 229 identical rows for one sid were not (#84).
        """
        key = archive_mod.refusal_key(sid, action)
        if self.noted is None:
            self.noted = self.load_noted()
        if key in self.noted:
            return
        self.noted.add(key)
        self._emit({"type": "dispatch.archived_sid", "sid": sid,
                    "action": (action or {}).get("kind"),
                    "assignment": (action or {}).get("assignment_id")})

    def load_noted(self) -> set:
        """Every archive refusal the current event log already records."""
        path = self._events_path() if callable(self._events_path) else self._events_path
        if path is None:
            return set()
        return archive_mod.load_noted(path)
