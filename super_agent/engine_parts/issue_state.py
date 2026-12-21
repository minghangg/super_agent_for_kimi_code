"""The ``closed`` terminal-state memo (#134 step 5).

Only one of the three answers may be remembered, and the reason is asymmetric:
``unknown`` is a *failed* read, so caching it makes one outage permanent;
``open`` changes, so caching it hides a close forever; ``closed`` is terminal
for a given issue number, and a reopened issue re-enters ``issues()`` and is
treated as live again.

Kept here rather than inline in ``engine.py`` because ``engine.py`` is over the
file-size line: new state helpers belong in ``engine_parts/``.
"""
from __future__ import annotations


class ClosedStates:
    """Memo of issue numbers already proven closed."""

    def __init__(self) -> None:
        self._closed: set[int] = set()

    def known(self, number: int) -> bool:
        return int(number) in self._closed

    def remember(self, number: int) -> None:
        self._closed.add(int(number))

    def state(self, number: int, read) -> str:
        """``read()``'s answer, memoised only when it is ``closed``."""
        if self.known(number):
            return "closed"
        state = str(read() or "unknown")
        if state == "closed":
            self.remember(number)
        return state


def engine_state(host, issue, now) -> str:
    """``source.issue_state`` memoised on the host's closed set.

    A failed read is reported once and folded to ``unknown``, never to
    ``closed``: an outage must not look like the end state, and only the
    terminal answer is remembered (see the module docstring).
    """
    number = int(issue)
    return host._closed_states.state(
        number, lambda: read_state(host.source, number,
                                   host.store.log_event, now))


def host_state(host, now):
    """``engine_state`` bound to a host: the seam its readers receive.

    An instance-level override wins, exactly as the method it replaced did:
    a test that sets ``engine._issue_state = lambda issue: "closed"`` still
    decides.
    """
    override = getattr(host, "_issue_state", None)
    if override is not None:
        return override
    return lambda issue: engine_state(host, issue, now)


def read_state(source, number: int, log, now) -> str:
    """``source.issue_state`` with a failed read reported and folded to unknown."""
    try:
        return str(source.issue_state(int(number)) or "unknown")
    except Exception as exc:  # noqa: BLE001  unknown, never closed
        log({"type": "issue.state_unreadable", "at": now(), "issue": int(number),
             "error": f"{type(exc).__name__}: {exc}"})
        return "unknown"
