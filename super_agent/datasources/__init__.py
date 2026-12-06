"""Issue sources: what an issue tracker has to offer the engine (#206).

This package holds **the protocol only**. No implementation lives here: the
GitHub one is still ``super_agent/github/`` (reads) and
``super_agent/issue_transport.py`` (writes), untouched by this batch. The
protocol exists so a second source has a shape to conform to and so the
migration in ``docs/architecture/datasources.md`` has something to be checked
against at each step.

Why a protocol and not a base class
-----------------------------------
The three existing sources (``LiveSource``, ``NullSource``, ``FixtureSource``)
were written before this file and inherit from nothing. ``typing.Protocol``
describes them as they are; a base class would demand they change their
declaration, which is the "zero behaviour change" boundary this batch keeps.

The comment shape is the contract, not a suggestion
--------------------------------------------------
``super_agent/github/source.py::_normalise`` already answers with exactly six
keys, and the engine reads three of them directly:

* ``id`` — the comment id, which is the cursor. ``engine_parts/consume.py``
  and ``engine_parts/review_routes.py`` do ``int(comment["id"])``;
* ``body`` — where the markers live (``markers.parse_five`` and friends);
* ``author`` — who wrote it, for the identity rule in ``session_contract`` §6.

A source that omits ``id`` has no cursor and would re-read from zero every
round. That is why :func:`check_comments` refuses such rows instead of trusting
the method signature alone.

Provider is never part of the key
---------------------------------
``launcher_parts/backends.py::IssueRef`` says why: a provider inside the key
splits one issue into two threads the moment the provider switches, and every
cursor silently starts over. :class:`IssueSource` therefore has no ``key()``
method — keys come from :func:`super_agent.issuekey.thread_key` and are the same
for every source.

Nothing here touches the network
--------------------------------
:func:`check_source` reads no remote state: it asks whether the methods exist,
never calls them with a probe issue. A check that fetched would make a
documentation helper into a request, and would report "unreachable server" as
"not a source".
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

#: The keys every comment dict must carry. Order is not significant; presence is.
COMMENT_KEYS = ("id", "issue", "body", "author", "created_at", "session_key")

#: Methods a read-side source must answer. Order matches :class:`IssueSource`.
SOURCE_METHODS = ("issues", "comments", "paged", "title", "flow", "issue_state")


@runtime_checkable
class Comment(Protocol):
    """One comment as the engine consumes it.

    Mirrors the dict ``github/source.py::_normalise`` produces. Declared as a
    protocol for documentation: the engine passes dicts around, and changing
    that to objects is a migration, not a documentation change.
    """

    id: int
    issue: int
    body: str
    author: str
    created_at: str
    session_key: str


@runtime_checkable
class Marker(Protocol):
    """A parsed marker: the first-line title plus what it asks for.

    ``markers.parse_five`` returns a dict, not this. The protocol exists to name
    the fields that matter across sources (``who``/``do``/``notify``/``project``/
    ``cid``) so a second source cannot invent a different spelling.
    """

    who: str
    do: str
    notify: str
    project: str
    cid: str


class IssueSource(Protocol):
    """Read side of one issue tracker.

    Every method below is already implemented by ``github/source.py:LiveSource``
    with these exact names and defaults. That is deliberate: the protocol is a
    description of the present, not a wish list for the future.

    **Unsupported is not empty.** A source that cannot answer a capability must
    raise, not return ``[]`` or ``None``: both read as "there is nothing there"
    and hide the gap (``rules/shared/rules/fail_loud.md`` §2.3). ``NullSource``
    returning ``""`` from :meth:`flow` is the compliant shape — an empty string
    is a distinguishable answer, an empty list is not.

    **Not runtime-checkable, on purpose.** ``isinstance(x, IssueSource)`` raises
    ``TypeError`` here. ``@runtime_checkable`` would only look at method *names*
    — it never reads a signature — so it would answer "yes" for an object whose
    ``comments`` takes no argument, which is exactly the kind of false green
    ``fail_loud`` §2.3 forbids. Shape questions go through :func:`check_source`,
    which is explicit about what it inspects.
    """

    #: Stable name of this source, used in configuration and in logs.
    provider: str

    def issues(self, limit: int = 20) -> list[int]:
        """Open issues, newest first, capped at ``limit``."""

    def comments(self, issue: int) -> list[dict]:
        """Every comment on one issue, in ascending id order."""

    def paged(self, issue: int, *, since_id: int = 0,
              max_pages: int = 10) -> list[dict]:
        """Comments after ``since_id``, within a page budget."""

    def title(self, issue: int) -> str:
        """The issue title, or ``""`` when there is none."""

    def flow(self, issue: int) -> str:
        """``flow:at`` / ``flow:standard`` as this source expresses it."""

    def issue_state(self, issue: int) -> str:
        """``open`` / ``closed``; ``unknown`` rather than a guess."""


class IssueWriter(Protocol):
    """Write side of one issue tracker.

    Nothing here is wired to a live source yet. ``issue_transport.py`` performs
    these actions through ``github/write_client.py``; this protocol names them
    so the migration can move one at a time without renaming the verbs.

    **A write that did not happen must not look like one that did.** The
    historical fault (``github/write_client.py`` docstring, P0-2) was a
    transport failure returning ``{}``, so the caller printed ``commented …
    id=None`` and wrote a ledger row for a comment nobody sent.
    """

    provider: str

    def comment(self, issue: int, body: str) -> int:
        """Post a comment and return its id; raise if it was not posted."""

    def close(self, issue: int) -> None:
        """Close the issue; raise if it is still open."""


def missing_methods(obj, names) -> list[str]:
    """``names`` that ``obj`` does not answer as callables; empty means complete.

    One implementation, two callers (:func:`check_source` and
    ``GithubIssueSource.__init__``). A second copy is how the two drift apart:
    one grows ``flow`` in the list and the other keeps the old six.
    """
    return [name for name in names if not callable(getattr(obj, name, None))]


def check_source(source) -> list[str]:
    """Problems with ``source`` as an :class:`IssueSource`; empty means fine.

    Shape only: which methods exist and are callable. No probe call is made, so
    this is safe to run against a live source with no budget spent.

    Returns problems rather than raising so a caller can report all of them at
    once. Known asymmetry, deliberately reported rather than hidden:
    ``github.source.BrokenSource`` has no ``flow`` method — it raises from the
    five it does have. So it fails this check, which is the honest answer: it
    stands in for a source that could not be constructed and is not one.
    """
    missing = missing_methods(source, SOURCE_METHODS)
    if not missing:
        return []
    label = getattr(source, "provider", "") or type(source).__name__
    return [f"{label} 不是完整的 IssueSource：缺可调用方法 {', '.join(missing)}"]


def check_comments(rows) -> list[str]:
    """Problems with comment rows against :data:`COMMENT_KEYS`; empty is fine.

    Takes rows the caller already holds, so nothing is fetched here either. Only
    the first row is inspected: a source either produces the shape or it does
    not, and listing every row would bury the one sentence that matters.
    """
    if not isinstance(rows, list):
        return [f"评论应为 list，实际是 {type(rows).__name__}"]
    if not rows:
        return []
    row = rows[0]
    if not isinstance(row, dict):
        return [f"评论元素应为 dict，实际是 {type(row).__name__}"]
    missing = [key for key in COMMENT_KEYS if key not in row]
    if missing:
        return [f"评论缺键 {', '.join(missing)}（契约键见 COMMENT_KEYS）"]
    return []


class GithubIssueSource:
    """A GitHub ``LiveSource`` seen through :class:`IssueSource` (#206).

    **This is a seam, not a second implementation.** Every method forwards to
    the wrapped source unchanged; there is no policy, no caching and no error
    translation here, because a wrapper that adds behaviour is the "two sources
    of truth" shape this batch avoids.

    It exists for two reasons:

    * a caller can depend on the protocol without importing
      ``super_agent.github`` — which is what makes the migration in
      ``docs/architecture/datasources.md`` possible one step at a time;
    * it is the executable proof that the protocol describes a real object.
      ``tests/test_iss206_architecture.py`` drives it against a fixture, so
      "the protocol is feasible" is a test result rather than a claim.

    The wrapped object is constructed by the caller. This class never builds a
    ``LiveSource`` itself: doing so would pick a token source and an HTTP
    policy, which is ``github.source.build``'s single job.
    """

    provider = "github"

    def __init__(self, source) -> None:
        missing = missing_methods(source, SOURCE_METHODS)
        if missing:
            raise TypeError(
                f"GithubIssueSource 需要完整的读侧源，缺：{', '.join(missing)}")
        self._source = source

    def issues(self, limit: int = 20) -> list[int]:
        return self._source.issues(limit)

    def comments(self, issue: int) -> list[dict]:
        return self._source.comments(issue)

    def paged(self, issue: int, *, since_id: int = 0,
              max_pages: int = 10) -> list[dict]:
        return self._source.paged(issue, since_id=since_id, max_pages=max_pages)

    def title(self, issue: int) -> str:
        return self._source.title(issue)

    def flow(self, issue: int) -> str:
        return self._source.flow(issue)

    def issue_state(self, issue: int) -> str:
        return self._source.issue_state(issue)


__all__ = [
    "COMMENT_KEYS",
    "SOURCE_METHODS",
    "Comment",
    "GithubIssueSource",
    "IssueSource",
    "IssueWriter",
    "Marker",
    "check_comments",
    "check_source",
    "missing_methods",
]
