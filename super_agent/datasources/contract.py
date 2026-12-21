"""The structured answers an IssueSource returns: a page walk, a listing (P6-1).

Why this module
---------------
``PagedComments`` (in ``paged_comments``) already carried the two claims, but a
source could still answer with a plain list and every consumer read static rows
as the whole listing. P6-1 makes the claim part of the **type**:

* :class:`PageResult` - ``rows`` / ``pagination_complete`` / ``contiguous`` /
  ``pages`` / ``stop_reason``, one page walk;
* :class:`IssueListing` - ``numbers`` / ``labels`` / ``complete`` / ``reason``,
  one issue listing.

The normalisers (:func:`as_page_result`, :func:`as_issue_listing`) are the only
accepted conversion, and both refuse a bare ``list``: "the list is the listing"
is the contract this change removes. A source that wants its list accepted must
declare it in the adapter's ``WHOLE_LISTING_SOURCES`` table, where the reason is
written down.

Kept out of ``datasources/__init__`` because that file also holds the protocols
and the checks, and the result shapes are a subject of their own.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class PageResult:
    """One page walk, with the claims the walk actually proved (P6-1).

    Five fields, matching ``paged_comments.PagedComments`` so the two cannot
    disagree about what a walk returns:

    ``rows``               every comment the walk collected, ascending id;
    ``pagination_complete``the walk positively reached the end of the listing;
    ``contiguous``         everything **above the cursor** is present (weaker);
    ``pages``              the page entries the walk recorded;
    ``stop_reason``        why it stopped (``""`` when it ran to the end).

    ``rows`` is a sequence, and :class:`PageResult` is **not** a list: a consumer
    that needs "the rows" asks for ``.rows``, so "I hold a page walk" and "I hold
    a list" cannot be mistaken for each other. A source that already returns
    ``PagedComments`` is accepted by :func:`as_page_result` unchanged.
    """

    rows: list = field(default_factory=list)
    pagination_complete: bool = False
    contiguous: bool = False
    pages: list = field(default_factory=list)
    stop_reason: str = ""

    def __len__(self) -> int:
        return len(self.rows)

    def __iter__(self):
        return iter(self.rows)


def as_page_result(walked) -> PageResult:
    """Normalise a walk answer: ``PageResult``, ``PagedComments``, or refuse.

    A **plain list** carries no claim, and P6-1 does not accept one: "the list
    is the listing" was the contract that let a first page pass as a full read.
    A source that can only produce a list must wrap it with ``complete=``
    explicitly - the only way to say "I know this is everything" is to say it.
    """
    if isinstance(walked, PageResult):
        return walked
    if isinstance(walked, list) and hasattr(walked, "pagination_complete"):
        return PageResult(rows=list(walked),
                          pagination_complete=bool(walked.pagination_complete),
                          contiguous=bool(getattr(walked, "contiguous", False)),
                          pages=list(getattr(walked, "pages", []) or []),
                          stop_reason=str(getattr(walked, "stop_reason", "") or ""))
    raise TypeError(
        f"paged() 必须返回 PageResult/PagedComments（带完整性声明），"
        f"实际是 {type(walked).__name__}；普通 list 不再代表完整")


@dataclass(frozen=True)
class IssueListing:
    """One issue listing, with completeness stated instead of implied (P6-1).

    ``labels`` maps each returned number to its labels (the REST shape, or plain
    strings). ``complete`` is the listing walk's own claim; ``reason`` says why a
    walk stopped short. A source that answers with a plain ``list`` of numbers is
    **not** accepted as complete - see :func:`as_issue_listing`.
    """

    numbers: list
    labels: dict = field(default_factory=dict)
    complete: bool = False
    reason: str = ""

    def __iter__(self):
        return iter(self.numbers)

    def __len__(self) -> int:
        return len(self.numbers)


def as_issue_listing(answer, *, labels: dict | None = None) -> IssueListing:
    """Normalise an ``issues()`` answer; a bare list must declare completeness.

    ``labels`` is the second half of ``issues_with_labels()``, which legacy
    sources answer as a tuple; a caller holding that tuple passes it here.
    """
    if isinstance(answer, IssueListing):
        return answer
    raise TypeError(
        f"issues() 必须返回 IssueListing（含 complete 声明），"
        f"实际是 {type(answer).__name__}；普通 list 不再代表完整")


__all__ = [
    "IssueListing",
    "PageResult",
    "as_issue_listing",
    "as_page_result",
]
