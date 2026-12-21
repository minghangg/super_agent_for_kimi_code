"""One failure judgement for ``cli run`` and the launcher (#P4-1).

Before this module the two entries wrote the same policy twice and drifted:
``runloop`` counted consecutive failures and had a 600 s budget, while the
launcher kept no streak at all - a component that failed every round produced a
red health row and a loop that never stopped. Two numbers in two files is the
shape that always ends with one of them being wrong.

What a failure **is** now has one answer (:func:`classify`):

* the round raised;
* ``summary["errors"]`` is non-empty;
* ``summary["source_fatal"]`` is true - a fault retrying cannot fix (a 401);
* a service component returned or raised.

What to do about it has one answer (:class:`Policy`):

* a **fatal** fault stops at once (``reason="fatal"``);
* otherwise N consecutive failures **or** a wall-clock budget ends the run,
  whichever comes first (``reason="max_failures"``). The budget exists because
  raising N cannot buy an hour of retrying a broken link.

Severity is per component, declared at registration:

* ``critical`` (engine, source, the AT leg when the deployment enabled it) - a
  failure counts toward the budget and can stop the host;
* ``optional`` (the page, the reporter, readapi) - a failure is recorded in the
  aggregate health and **does not** stop the host, but it does make ``ready``
  false: a page that cannot bind is not a healthy launcher.

Nothing here writes: the callers own the event log and the health snapshot. The
stop reason a caller persists is the one this module returns, so the number and
the sentence cannot disagree.
"""
from __future__ import annotations

from dataclasses import dataclass, field

#: Consecutive failures that end a run. Three, not ten (user ruling 2026-11-28:
#: an engine that keeps running while it keeps failing is worse than one that
#: stops). A couple of network blips pass; a third in a row is a broken link.
DEFAULT_MAX_FAILURES = 3

#: Wall-clock ceiling on one failure streak. ``fail_loud`` §2.2: rounds and time
#: are both honoured, whichever comes first.
FAIL_BUDGET_S = 600.0

#: Severity labels a component declares at registration.
CRITICAL = "critical"
OPTIONAL = "optional"

FATAL = "fatal"
MAX_FAILURES = "max_failures"
SIGNAL = "signal"
MAX_ROUNDS = "max_rounds"

#: Stop reasons that mean "this run failed", for the exit code.
FAILED_REASONS = (FATAL, MAX_FAILURES)


def is_failed(reason: str) -> bool:
    """True when ``reason`` should end the process non-zero."""
    return str(reason) in FAILED_REASONS


@dataclass
class Policy:
    """The numbers one run honours. Defaults are the only copy of them."""

    max_failures: int = DEFAULT_MAX_FAILURES
    budget_s: float = FAIL_BUDGET_S

    def __post_init__(self) -> None:
        self.max_failures = max(1, int(self.max_failures))
        self.budget_s = float(self.budget_s)


@dataclass
class Verdict:
    """The answer for one round or one component run.

    ``failed`` - did this count as a failure. ``fatal`` - must the host stop
    now. ``error`` - the sentence to persist (never a traceback). ``severity`` -
    which component rule applied. ``exhausted`` - the streak crossed a limit and
    the caller should stop with ``reason``.
    """

    failed: bool = False
    fatal: bool = False
    error: str = ""
    severity: str = CRITICAL
    exhausted: bool = False
    reason: str = ""
    counts: bool = True

    def as_dict(self) -> dict:
        return {"failed": self.failed, "fatal": self.fatal,
                "error": self.error, "severity": self.severity,
                "exhausted": self.exhausted, "reason": self.reason,
                "counts": self.counts}


@dataclass
class Streak:
    """Consecutive failures and when the streak began.

    One object per run, so the counter and the clock that decides the budget are
    never kept apart. ``record`` takes a :class:`Verdict` and returns whether the
    budget is now exhausted; ``reset`` is called on any clean round.
    """

    policy: Policy = field(default_factory=Policy)
    consecutive: int = 0
    started_at: float = 0.0
    #: Set on the first failure, so a streak that begins at clock zero still
    #: measures its budget (``started_at > 0`` would silently never fire).
    running: bool = False

    def reset(self) -> None:
        self.consecutive = 0
        self.started_at = 0.0
        self.running = False

    def record(self, verdict: Verdict, now: float) -> Verdict:
        """Apply ``verdict``; fill in ``exhausted``/``reason`` when it is over."""
        if not verdict.failed:
            self.reset()
            return verdict
        if not verdict.counts or verdict.severity == OPTIONAL:
            # Recorded in the health row, never a reason to stop the host.
            return verdict
        if verdict.fatal:
            verdict.exhausted = True
            verdict.reason = FATAL
            return verdict
        if not self.running:
            self.started_at = float(now)
            self.running = True
        self.consecutive += 1
        over_time = (float(now) - self.started_at) >= self.policy.budget_s
        if self.consecutive >= self.policy.max_failures or over_time:
            verdict.exhausted = True
            verdict.reason = MAX_FAILURES
        return verdict


def classify(summary: dict | None, *, error: BaseException | None = None,
             severity: str = CRITICAL) -> Verdict:
    """One answer for one run: raised, ``errors``, ``source_fatal``, or clean.

    ``error`` is the exception the caller caught (``None`` when the run
    returned). A returned ``summary`` may still carry ``errors`` or
    ``source_fatal``, and both count: a round that swallowed its own exception
    into ``errors`` is exactly the "looks fine, reports a fault" shape the
    fail-loud rule forbids, so it is a failure here too.
    """
    sev = severity_of(severity)
    if error is not None:
        fatal = bool((summary or {}).get("source_fatal"))
        return Verdict(failed=True, fatal=fatal, severity=sev,
                       counts=sev == CRITICAL,
                       error=f"{type(error).__name__}: {error}")
    data = summary if isinstance(summary, dict) else {}
    errors = [str(e) for e in (data.get("errors") or []) if str(e).strip()]
    if data.get("source_fatal"):
        return Verdict(failed=True, fatal=True, severity=sev,
                       counts=sev == CRITICAL,
                       error="; ".join(errors) or "source_fatal")
    if errors:
        return Verdict(failed=True, severity=sev, counts=sev == CRITICAL,
                       error="; ".join(errors))
    return Verdict(severity=sev)


def severity_of(value: str) -> str:
    """``critical`` unless the caller said ``optional``."""
    return OPTIONAL if str(value) == OPTIONAL else CRITICAL


def optional_failure(verdict: Verdict) -> bool:
    """True when a failure is recorded but must not stop the host."""
    return bool(verdict.failed and not verdict.fatal and verdict.severity == OPTIONAL)


__all__ = [
    "CRITICAL",
    "DEFAULT_MAX_FAILURES",
    "FAIL_BUDGET_S",
    "FATAL",
    "MAX_FAILURES",
    "MAX_ROUNDS",
    "OPTIONAL",
    "SIGNAL",
    "Policy",
    "Streak",
    "Verdict",
    "classify",
    "is_failed",
    "optional_failure",
]
