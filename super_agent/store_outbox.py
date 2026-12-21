"""The outbox state machine: strict reads, transitions, recovery, counters.

Input: the ``outbox_state.json`` and ``outbox.jsonl`` paths, the counters file,
the history bound, the stale threshold, and one explicit callable - the atomic
text writer. ``Store`` supplies all of them; this module reads no ``Store``
member and keeps no second copy of its state.

Output: the transition records of ``prepared -> in_flight -> done`` and
``uncertain -> reconcile -> done | waiting_person``, plus the recovery,
reconcile-queue, waiting-person and stuck queries, and the external-action
counter every transition row reports.

Failure: reads go through :mod:`super_agent.outbox_guard`; a transient lock and
a damaged file both raise ``OutboxRefused``, and a write re-validates first.
A fresh root is the only case that yields the empty state.

Ownership: ``Store`` composes one :class:`StoreOutbox` and forwards its old
public methods until callers move over.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from . import log_rotate, outbox_guard

OUTBOX_PREPARED = "prepared"
OUTBOX_IN_FLIGHT = "in_flight"
OUTBOX_DONE = "done"
OUTBOX_UNCERTAIN = "uncertain"
OUTBOX_RECONCILE = "reconcile"
OUTBOX_WAITING = "waiting_person"

# Statuses that mean "not finished"; these live in outbox_state.json.
# ``waiting_person`` is included even though it is a reconcile *outcome*: a
# person has not decided yet, so the record must stay visible in the state file
# (and survive history rotation) rather than vanish the moment it is written.
UNFINISHED = (OUTBOX_PREPARED, OUTBOX_IN_FLIGHT, OUTBOX_UNCERTAIN,
              OUTBOX_RECONCILE, OUTBOX_WAITING)

# Actions whose remote effect is not observable by id alone. A timeout is never
# retried blind; it must be reconciled against the recorded remote id first.
NON_IDEMPOTENT = frozenset({"create", "send", "comment", "create_worker",
                            "create_qa", "archive", "close"})


def action_id(assignment_id: str | None, verb: str, input_ref: str) -> str:
    """Stable identity: ``assignment + verb + input_ref``.

    Without an assignment the triple is hashed so the id stays stable across
    restarts while remaining short and filesystem-safe.

    The id is the *base* identity, not necessarily the key of one attempt: a
    second attempt of the same action gets a ``#<n>`` suffix from
    :meth:`StoreOutbox.begin`, so it can never overwrite the first one.
    """
    verb = str(verb or "")
    input_ref = str(input_ref or "")
    if assignment_id:
        return f"{assignment_id}:{verb}:{input_ref}"
    digest = hashlib.sha256(f"{verb}|{input_ref}".encode()).hexdigest()
    return f"h-{digest[:24]}"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(
        timespec="seconds")


class StoreOutbox:
    """The outbox files and their state machine, apart from ``Store``.

    Every path, bound and collaborator arrives as an explicit parameter, so the
    object can be built and exercised without a ``Store`` and cannot reach into
    one.
    """

    def __init__(self, *, state_path: str | Path, history_path: str | Path,
                 write_text, max_history_lines: int = 5_000,
                 stale_s: float = 300.0, counters_path: str | Path | None = None,
                 external_actions=None) -> None:
        self.state_path = Path(state_path)
        self.history_path = Path(history_path)
        self.max_history_lines = int(max_history_lines)
        self.stale_s = float(stale_s)
        self.counters_path = (Path(counters_path) if counters_path is not None
                              else self.state_path.with_name("counters.json"))
        # An injected reader is the compatibility path for a caller that keeps
        # its own counter store; without one the counter file is read here.
        self._external_actions = external_actions
        # Required, not defaulted: a second atomic-write implementation here
        # would drift from the one every other state file uses.
        self._write_text = write_text

    # ---------------------------------------------------------------- counters
    def load_counters(self) -> dict:
        """The persisted counters, defaulted to a readable shape.

        An unreadable or non-object file answers ``{"external_actions": 0}``:
        the counter is a tally, and a tally that cannot be read must not stop
        the work it counts. The write side is still atomic.
        """
        try:
            data = json.loads(self.counters_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"external_actions": 0}
        if not isinstance(data, dict):
            return {"external_actions": 0}
        data.setdefault("external_actions", 0)
        return data

    def save_counters(self, data: dict) -> None:
        self._write_text(self.counters_path,
                         json.dumps(data, ensure_ascii=False, indent=1,
                                    sort_keys=True) + "\n")

    def bump_external_actions(self, n: int = 1) -> int:
        """Count one more external action and stamp when it happened."""
        data = self.load_counters()
        data["external_actions"] = int(data.get("external_actions") or 0) + n
        data["last_external_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.save_counters(data)
        return data["external_actions"]

    def external_actions(self) -> int:
        """The total the history rows report (an injected reader wins)."""
        if self._external_actions is not None:
            return self._external_actions()
        return self.load_counters().get("external_actions", 0)

    # ------------------------------------------------------------- read / write
    def load_state(self) -> dict:
        """The outbox state, or :class:`outbox_guard.OutboxRefused`.

        The one gate for every outbox read and write. It used to fold an
        ``OSError``/``ValueError``/non-dict file into ``actions={}``, which is
        the claim "nothing was ever dispatched" - the exact claim that makes the
        at-most-once guard send a second copy. Now only a **missing** file (a
        fresh root) yields the empty state; a transient lock and a damaged file
        both raise, with the path and the reason in the message.
        """
        return outbox_guard.load(self.state_path)

    def problem(self) -> str:
        """Why ``outbox_state.json`` cannot be used right now, or ``""``.

        Pure read: no write, no quarantine, no retry side effect beyond the
        bounded retries. Mirrors ``Store.index_problem`` so a health line names
        the file and the reason instead of saying "unreadable".
        """
        return outbox_guard.problem(self.state_path)

    def save_state(self, data: dict) -> None:
        """Write the state atomically, unless the file cannot be trusted.

        The same gate as the readers: a file that could not be read this
        process is never replaced by the state this process holds, and a
        structurally unusable value is refused before it reaches disk. A fresh
        root (no file) is written normally, so the first start still initialises.
        """
        _current, kind, error = outbox_guard.read(self.state_path)
        if kind not in ("", outbox_guard.MISSING):
            raise outbox_guard.OutboxRefused(kind, self.state_path, error)
        try:
            outbox_guard.validate(data)
        except outbox_guard.OutboxRefused as exc:
            raise outbox_guard.OutboxRefused(
                exc.kind, self.state_path, exc.reason) from None
        self._write_text(self.state_path,
                         json.dumps(data, ensure_ascii=False, indent=1,
                                    sort_keys=True) + "\n")

    def history(self, record: dict) -> None:
        """Bounded transition history (``outbox.jsonl``).

        A record passed here is already a finished observation and only goes to
        the rotating history. Stateful actions go through :meth:`begin` and its
        transitions, whose unfinished records live in ``outbox_state.json`` and
        therefore survive rotation.
        """
        log_rotate.append_bounded(self.history_path, record,
                                  self.max_history_lines)

    # -------------------------------------------------------------- transitions
    def _transition(self, aid: str, status: str, **fields) -> dict:
        """Write one history line and persist the new state atomically."""
        state = self.load_state()
        actions = state["actions"]
        rec = dict(actions.get(aid) or {})
        rec.update(fields)
        rec["action_id"] = aid
        rec["status"] = status
        rec["updated_at"] = time.time()
        rec.setdefault("created_at", rec["updated_at"])
        history = {"at": _iso(rec["updated_at"]), "action_id": aid,
                   "status": status, "kind": rec.get("kind"),
                   "external_actions_total": self.external_actions()}
        for key in ("verb", "input_ref", "assignment_id", "sid", "prompt_id",
                    "comment_id", "error", "reason", "attempt"):
            if fields.get(key) is not None:
                history[key] = fields[key]
        self.history(history)
        if status in UNFINISHED:
            actions[aid] = rec
        else:
            actions.pop(aid, None)
        self.save_state(state)
        return rec

    def begin(self, aid: str, *, verb: str, kind: str = "",
              assignment_id: str | None = None, input_ref: str = "",
              payload: dict | None = None, issue: int | None = None,
              reuse: bool = False) -> dict:
        """Persist ``prepared`` *before* the external call runs.

        ``aid`` is a *base* identity (:func:`action_id`). A new attempt of an
        action whose base id is still in ``outbox_state.json`` (``prepared``,
        ``in_flight``, ``uncertain``, ``reconcile``, ``waiting_person``) gets a
        ``#<n>`` suffix, so a second dispatch can never overwrite the first
        record - an ``uncertain`` action stays uncertain until it is
        reconciled. The counter lives in the state file, so it survives a
        restart.

        ``reuse=True`` keeps the given key instead: only replay of a
        ``prepared`` action uses it, because that record is certain not to have
        run and is the same attempt.
        """
        state = self.load_state()
        actions, attempts = state["actions"], state["attempts"]
        base = str(aid)
        n = int(attempts.get(base) or 0)
        if reuse and base in actions:
            n = max(n, 1)
        elif n < 1:
            n = 1 if base not in actions else 2
        else:
            n += 1
        key = base if n == 1 else f"{base}#{n}"
        while key in actions and key != base:
            n += 1
            key = f"{base}#{n}"
        attempts[base] = n
        # Persist the counter first: ``_transition`` reloads the state file.
        self.save_state(state)
        return self._transition(key, OUTBOX_PREPARED, verb=verb, kind=kind,
                                assignment_id=assignment_id,
                                input_ref=input_ref, payload=payload or {},
                                issue=issue, attempt=n)

    def mark_in_flight(self, aid: str) -> dict:
        return self._transition(aid, OUTBOX_IN_FLIGHT)

    def mark_done(self, aid: str, *, sid: str | None = None,
                  prompt_id: str | None = None, comment_id=None) -> dict:
        """Record the remote identity first, then mark ``done``."""
        return self._transition(aid, OUTBOX_DONE, sid=sid, prompt_id=prompt_id,
                                comment_id=comment_id)

    def mark_uncertain(self, aid: str, reason: str = "") -> dict:
        return self._transition(aid, OUTBOX_UNCERTAIN, reason=reason)

    def mark_reconciling(self, aid: str) -> dict:
        return self._transition(aid, OUTBOX_RECONCILE)

    def mark_reconciled(self, aid: str, outcome: str,
                        detail: str = "") -> dict:
        """``done`` or ``waiting_person`` after checking the remote side."""
        status = OUTBOX_WAITING if outcome == OUTBOX_WAITING else OUTBOX_DONE
        return self._transition(aid, status, reason=detail or outcome)

    # ------------------------------------------------------------------ queries
    def action(self, aid: str) -> dict | None:
        return (self.load_state()["actions"]).get(aid)

    def attempted(self, aid: str) -> int:
        """How many times this **base** action id has been attempted.

        Read-only. The counter is incremented in :meth:`begin` *before*
        the external call, and it outlives the action's own record, so a caller
        reads this to enforce at-most-once: ``0`` means "never attempted, safe
        to dispatch", anything else means "an attempt exists, do not send a
        second copy blindly".

        ``0`` is only ever answered from a readable state and only for a real
        zero. An empty string, a negative number, a boolean or any non-integer
        is a corrupt counter, not "never attempted": the permissive answer is
        the one that lets a second copy go out, so every unusable value is
        refused with the file and the key in the message.
        """
        state = self.load_state()
        raw = (state.get("attempts") or {}).get(str(aid))
        if raw is None:
            return 0
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            raise outbox_guard.OutboxRefused(
                outbox_guard.CORRUPT, self.state_path,
                f"attempts[{str(aid)!r}] is {raw!r}, not a non-negative "
                "integer") from None
        return raw

    def prune_attempts(self, prefix: str) -> list[str]:
        """Drop the ``attempts`` counters under ``prefix`` and return their keys.

        Only appropriate once the action under that prefix reached a terminal
        state and its tombstone is persisted: such an action is never re-read,
        so dropping the counter cannot resurrect a send. ``prefix`` may be a
        full base id (one action) or a longer fragment; a fragment is matched
        literally, so pruning ``asg_1_worker_1:archive:9001`` cannot touch
        ``asg_1_worker_1:bus_inject:9001``.
        """
        state = self.load_state()
        attempts = state.get("attempts") or {}
        prefix = str(prefix)
        victims = sorted(k for k in attempts
                         if str(k) == prefix or str(k).startswith(prefix))
        if not victims:
            return []
        for key in victims:
            attempts.pop(key, None)
        self.save_state(state)
        return victims

    def unfinished(self) -> dict:
        return dict(self.load_state()["actions"])

    def recover(self) -> dict:
        """Startup recovery. Never resends an in-flight action.

        ``prepared`` records are certain not to have run: they are the only
        replayable set. ``in_flight`` records may have run, so they become
        ``uncertain`` and join the reconcile queue. Anything already
        ``uncertain``/``reconcile`` stays there.
        """
        state = self.load_state()
        replayable, reconcile, moved = [], [], []
        for aid, rec in sorted(state["actions"].items()):
            status = rec.get("status")
            if status == OUTBOX_PREPARED:
                replayable.append(dict(rec))
            elif status == OUTBOX_IN_FLIGHT:
                moved.append(self.mark_uncertain(
                    aid, "restart while in_flight: remote result unknown"))
                reconcile.append(dict(moved[-1]))
            elif status in (OUTBOX_UNCERTAIN, OUTBOX_RECONCILE):
                reconcile.append(dict(rec))
        return {"replayable": replayable, "reconcile": reconcile,
                "moved_to_uncertain": [r["action_id"] for r in moved]}

    def reconcile_queue(self) -> list[dict]:
        actions = self.load_state()["actions"]
        return [dict(rec) for _, rec in sorted(actions.items())
                if rec.get("status") in (OUTBOX_UNCERTAIN, OUTBOX_RECONCILE)]

    def waiting_person(self) -> list[dict]:
        """Actions a person still has to resolve (doctor reports them apart)."""
        actions = self.load_state()["actions"]
        return [dict(rec) for _, rec in sorted(actions.items())
                if rec.get("status") == OUTBOX_WAITING]

    def stuck(self, now: float | None = None) -> list[dict]:
        """Unfinished actions older than ``stale_s`` (doctor's alarm)."""
        now = time.time() if now is None else float(now)
        out = []
        for rec in self.unfinished().values():
            if rec.get("status") not in (OUTBOX_IN_FLIGHT, OUTBOX_UNCERTAIN,
                                         OUTBOX_RECONCILE):
                continue
            try:
                age = now - float(rec.get("updated_at") or now)
            except (TypeError, ValueError):
                age = 0.0
            if age >= self.stale_s:
                item = dict(rec)
                item["age_s"] = round(age, 3)
                out.append(item)
        return out


__all__ = [
    "NON_IDEMPOTENT",
    "OUTBOX_DONE",
    "OUTBOX_IN_FLIGHT",
    "OUTBOX_PREPARED",
    "OUTBOX_RECONCILE",
    "OUTBOX_UNCERTAIN",
    "OUTBOX_WAITING",
    "UNFINISHED",
    "StoreOutbox",
    "action_id",
]
