"""Shape checks for the source contract: methods, page results, listings, writers.

Why this module (P6-1)
----------------------
``datasources/__init__`` holds the protocols and the GitHub seam. The checks are
a different subject - they answer "does this object behave like a source" - and
they were the reason that file passed the 300 logic-line target. Nothing else
changed: every name here is re-exported from the package, so a caller keeps one
import.

The one thing to keep in mind while reading: **a check never fetches unless the
caller asks it to.** ``check_source(src)`` reads method names; only
``check_source(src, sample_issue=N)`` calls anything, because that is an
explicit "probe the shapes and spend the budget" question.
"""
from __future__ import annotations

from ..launcher_parts.backends import UnsupportedCapability
from .contract import PageResult, as_issue_listing, as_page_result

#: The keys every comment dict must carry. Order is not significant; presence is.
COMMENT_KEYS = ("id", "issue", "body", "author", "created_at", "session_key")

#: Methods a read-side source must answer. Order matches the protocol.
SOURCE_METHODS = ("issues", "comments", "paged", "title", "flow", "issue_state")

#: The write capabilities a writer may declare.
WRITER_CAPABILITIES = ("comment", "close", "create", "label")



def missing_methods(obj, names) -> list[str]:
    """``names`` that ``obj`` does not answer as callables; empty means complete.

    One implementation, two callers (:func:`check_source` and
    ``GithubIssueSource.__init__``). A second copy is how the two drift apart:
    one grows ``flow`` in the list and the other keeps the old six.
    """
    return [name for name in names if not callable(getattr(obj, name, None))]


def check_source(source, *, sample_issue: int | None = None) -> list[str]:
    """Problems with ``source`` as an :class:`IssueSource`; empty means fine.

    Shape only: which methods exist and are callable, plus - when
    ``sample_issue`` names one - the **return shapes** of the two reads P6-1
    fixes: ``paged()`` must be a structured result, and ``comments()`` must not
    be a plain list pretending to be the whole listing.

    The probe is opt-in because it fetches. A caller that must not spend budget
    (``doctor``, the protocol check in the docs) passes no issue and gets the
    method-name answer only.

    Returns problems rather than raising so a caller can report all of them at
    once. Known asymmetry, deliberately reported rather than hidden:
    ``github.source.BrokenSource`` has no ``flow`` method — it raises from the
    five it does have. So it fails this check, which is the honest answer: it
    stands in for a source that could not be constructed and is not one.
    """
    label = getattr(source, "provider", "") or type(source).__name__
    missing = missing_methods(source, SOURCE_METHODS)
    if missing:
        return [f"{label} 不是完整的 IssueSource：缺可调用方法 {', '.join(missing)}"]
    if sample_issue is None:
        return []
    return _probe_shapes(source, int(sample_issue), label)


def _probe_shapes(source, issue: int, label: str) -> list[str]:
    """The opt-in half of :func:`check_source`: call the two reads once each."""
    problems: list[str] = []
    try:
        walked = source.paged(issue, since_id=0, max_pages=1)
    except Exception as exc:            # noqa: BLE001  a failed probe is a problem
        problems.append(f"{label}.paged 探测失败：{type(exc).__name__}: {exc}")
    else:
        problems += [f"{label}.paged: {p}" for p in check_page_result(walked)]
    try:
        whole = source.comments(issue)
    except Exception as exc:            # noqa: BLE001  a failed probe is a problem
        return problems + [f"{label}.comments 探测失败：{type(exc).__name__}: {exc}"]
    if _is_bare_list(whole):
        problems.append(
            f"{label}.comments 返回普通 list：无法证明全量，"
            f"必须声明 complete 或抛错")
    else:
        problems += [f"{label}.comments: {p}"
                     for p in check_page_result(whole)]
    return problems


def _is_bare_list(answer) -> bool:
    """A list with no completeness claim attached."""
    return isinstance(answer, list) and not hasattr(answer, "pagination_complete")


def check_writer(writer) -> list[str]:
    """Problems with an :class:`IssueWriter`'s declared capabilities.

    Shape only, like :func:`check_source`: a capability in ``capabilities`` must
    have a callable behind it, and an unknown name is refused. What a writer
    does when an undeclared verb is called is a runtime question, answered by
    :func:`require_capability` in the tests that exercise it.
    """
    declared = tuple(getattr(writer, "capabilities", ()) or ())
    label = getattr(writer, "provider", "") or type(writer).__name__
    problems: list[str] = []
    unknown = [name for name in declared if name not in WRITER_CAPABILITIES]
    if unknown:
        problems.append(
            f"{label} 声明了未知能力 {unknown}（允许 {WRITER_CAPABILITIES}）")
    for name in declared:
        if not callable(getattr(writer, name, None)):
            problems.append(f"{label} 声明了 {name!r} 但该方法是不可调用的")
    return problems


def require_capability(writer, name: str) -> None:
    """Raise :class:`UnsupportedCapability` unless ``writer`` declares ``name``.

    The one-line guard an implementation calls at the top of every write method:
    a verb the writer does not declare must fail loudly, never answer with a
    success-shaped value.
    """
    declared = tuple(getattr(writer, "capabilities", ()) or ())
    if name not in declared:
        raise UnsupportedCapability(
            getattr(writer, "provider", "") or type(writer).__name__, name)


def check_comments(rows) -> list[str]:
    """Problems with comment rows against :data:`COMMENT_KEYS`; empty is fine.

    Takes rows the caller already holds, so nothing is fetched here either. Only
    the first row is inspected: a source either produces the shape or it does
    not, and listing every row would bury the one sentence that matters.

    A :class:`PageResult` is accepted too, and its ``rows`` are what get checked;
    the completeness claims are :func:`check_page_result`'s question.
    """
    if isinstance(rows, PageResult):
        rows = rows.rows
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


def check_page_result(walked) -> list[str]:
    """Problems with one ``paged()``/``comments()`` answer's structure.

    Four questions, all answerable without a network:

    * is it a structured result at all (a bare list is refused - P6-1);
    * do its rows carry the six comment keys;
    * are the completeness fields present with boolean values;
    * does an incomplete walk say why? Without a ``stop_reason`` a consumer
      cannot tell "stopped at the budget" from "the source never looked".
    """
    try:
        result = as_page_result(walked)
    except TypeError as exc:
        return [str(exc)]
    problems = check_comments(result.rows)
    for name in ("pagination_complete", "contiguous"):
        if not isinstance(getattr(result, name, None), bool):
            problems.append(f"{name} 必须是 bool")
    if not isinstance(result.stop_reason, str):
        problems.append("stop_reason 必须是字符串")
    elif not result.pagination_complete and not result.stop_reason:
        problems.append("不完整的 page 结果必须给出 stop_reason")
    return problems


def check_issue_listing(answer) -> list[str]:
    """Problems with one ``issues()`` answer: shape plus its completeness claim."""
    try:
        listing = as_issue_listing(answer)
    except TypeError as exc:
        return [str(exc)]
    problems: list[str] = []
    if not isinstance(listing.numbers, list):
        problems.append(
            f"numbers 应为 list，实际是 {type(listing.numbers).__name__}")
    if not isinstance(listing.complete, bool):
        problems.append("complete 必须是 bool")
    if not isinstance(listing.labels, dict):
        problems.append(
            f"labels 应为 dict，实际是 {type(listing.labels).__name__}")
    elif not listing.complete and not listing.reason:
        problems.append("不完整的列表必须给出 reason")
    return problems




#: Sources whose plain ``list`` answer **is** the whole listing, with the claim
#: each one may honestly make. Named here on purpose: P6-1 requires an adapter
#: to *declare* completeness instead of inferring it, and a type-name table with
#: its reason beside it is a declaration a reviewer can read. A source not named
#: here that answers with a plain list is refused by ``as_page_result``.
#:
#: ``NullSource`` declares **False**: "no backend" is not "read everything", and
#: its ``paged()`` already says so.
WHOLE_LISTING_SOURCES = {
    "FixtureSource": (True, "fixture 文件就是全部列表"),
    "NullSource": (False, "没有后端配置：空列表不是全量证明"),
}


def listing_is_declared_whole(source) -> bool:
    """Did this adapter declare ``source``'s plain list to be its whole listing?"""
    return type(source).__name__ in WHOLE_LISTING_SOURCES


def declared_whole(source) -> tuple[bool, str]:
    return WHOLE_LISTING_SOURCES[type(source).__name__]



__all__ = [
    "COMMENT_KEYS",
    "SOURCE_METHODS",
    "WHOLE_LISTING_SOURCES",
    "WRITER_CAPABILITIES",
    "check_comments",
    "check_issue_listing",
    "check_page_result",
    "check_source",
    "check_writer",
    "declared_whole",
    "listing_is_declared_whole",
    "missing_methods",
    "require_capability",
]
