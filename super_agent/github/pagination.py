"""Follow ``Link`` to the end of a listing, and say whether the end was reached.

Why this module exists (P4-4)
-----------------------------
Every list read in this package used to be "one request, then stop". Two
consequences, both measured:

* a repository with more open issues than one page silently looked complete, so
  an absent number was read as a closed one (#178);
* a page that failed mid-listing could be folded into a short list, which is
  indistinguishable from "the listing ended here".

The fix is one walk, used by every list read: keep following ``rel="next"``
until the API stops offering one, and report two separate facts.

* ``complete`` - the listing was read to its end, so the rows are the whole
  listing;
* ``pages`` / ``reason`` - what was fetched and why the walk stopped, so a
  caller can tell "the API said this was the end" from "we ran out of budget".

A failure is **never** folded into a partial result: :class:`PageFetchFailed`
carries the page number and the original message (so
:func:`super_agent.engine_parts.source_faults.classify` still sees a timeout as
transient), and the caller sees an exception instead of the pages that did
arrive. Returning page 1 after page 2 died is exactly the "first page pretends
to be complete" defect this module exists to prevent.

No budget is invented here beyond :data:`MAX_LISTING_PAGES`: a cap is a
statement about *this round's* work, and a walk that hit one must say
``complete=False`` rather than call the prefix the whole listing.
"""
from __future__ import annotations

import re

from .errors import SourceError

#: Hard ceiling on pages one listing walk may read. 50 pages at 100 rows is
#: 5,000 open issues - far past any deployment - and exists only so a malformed
#: or looping ``Link`` cannot spin forever. Hitting it reports ``complete=False``.
MAX_LISTING_PAGES = 50


class PageFetchFailed(SourceError):
    """A page inside a listing failed; no partial listing is returned.

    Subclasses :class:`SourceError` so existing ``except SourceError`` handlers
    keep working, and keeps the original text verbatim: the fault classifier
    reads messages, and rewriting one into "listing failed" would turn a
    transient timeout into a fatal stop.
    """

    def __init__(self, page: int, cause: object):
        self.page = int(page)
        self.cause = cause
        super().__init__(f"page {self.page}: {cause}")


class PagedRows:
    """Rows of one listing walk, plus what the walk proved.

    Deliberately not a ``list``: a caller that only needs numbers must read
    ``rows`` explicitly, because ``complete`` is the fact the caller usually
    needs and a bare list makes it easy to forget.
    """

    def __init__(self, rows, *, complete: bool, pages: list | None = None,
                 reason: str = ""):
        self.rows = list(rows)
        self.complete = bool(complete)
        self.pages = list(pages or [])
        self.reason = str(reason)

    def __len__(self) -> int:
        return len(self.rows)

    def __iter__(self):
        return iter(self.rows)

    def __repr__(self) -> str:
        return (f"PagedRows(rows={len(self.rows)}, complete={self.complete}, "
                f"pages={[p.get('page') for p in self.pages]}, "
                f"reason={self.reason!r})")


def fetch_absolute(url: str, *, token: str = "", timeout_s: float = 15.0):
    """GET an absolute URL the server handed back; ``(payload, headers)``.

    The URL comes from ``Link``, so it already names the resource. Rebuilding it
    from ``page=`` is what GitHub refuses past its page-number limit (422 on
    every large repository, measured), which is why the walk follows the link
    instead of recomputing it.
    """
    from . import client

    headers = {"Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28",
               "User-Agent": "super-agent-engine"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        resp = client.get(url, headers=headers, timeout_s=timeout_s)
    except client.HttpError as exc:
        raise SourceError(f"GitHub {exc.status} on {url}: {exc.detail}") from exc
    return resp.body, dict(resp.headers)


def issue_page(page: int, url: str | None, *, repo: str, page_size: int,
               get, token: str = "", timeout_s: float = 15.0):
    """``(payload, headers)`` for one open-issues page.

    ``url`` is the ``rel="next"`` link when the server named one. Past GitHub's
    page-number limit (422 on ``page=11`` for every large repository, measured
    on three public repos) that link carries the ``after=`` cursor and is the
    only supported way forward; page 1 has no such link and is asked by number.
    """
    if url:
        return fetch_absolute(url, token=token, timeout_s=timeout_s)
    body = get(f"/repos/{repo}/issues",
               {"state": "open", "per_page": page_size, "page": page})
    return body, {}


def link_pages(headers: dict) -> dict:
    """``{rel: page_number}`` from a ``Link`` header; ``{}`` when absent.

    ``Link`` is the API's own statement about pagination, so it is the only
    thing the walk trusts for "there is another page". Reading it generically
    keeps ``next`` and ``last`` from growing two parsers that disagree.

    A link with no ``page=`` is still a link: on a listing past GitHub's
    page-number limit the header carries ``after=<cursor>`` beside
    ``page=2``, and the *whole URL* — not the page number — is what must be
    followed. See :func:`link_urls`.
    """
    raw = ""
    for name, value in (headers or {}).items():
        if str(name).lower() == "link":
            raw = str(value)
            break
    out: dict[str, int] = {}
    for part in raw.split(","):
        rel = re.search(r'rel\s*=\s*"?([A-Za-z]+)"?', part)
        page = re.search(r"[?&]page=(\d+)", part)
        if rel and page:
            out.setdefault(rel.group(1).lower(), int(page.group(1)))
    return out


def link_urls(headers: dict) -> dict:
    """``{rel: absolute URL}`` from a ``Link`` header; ``{}`` when absent.

    GitHub answers ``page=11`` on the issues listing with **422** — "pagination
    with the page parameter is not supported for large datasets, please use
    cursor based pagination" — for every repository once the dataset is large
    enough (measured on three unrelated public repos). Its ``rel="next"`` link
    already carries the cursor (``after=…``), so following the URL is both
    supported and simpler than reconstructing a page number.

    A walk driven by URLs also stops inventing order: the server decides what
    "next" means.
    """
    raw = ""
    for name, value in (headers or {}).items():
        if str(name).lower() == "link":
            raw = str(value)
            break
    out: dict[str, str] = {}
    for part in raw.split(","):
        rel = re.search(r'rel\s*=\s*"?([A-Za-z]+)"?', part)
        url = re.search(r"<([^>]+)>", part)
        if rel and url:
            out.setdefault(rel.group(1).lower(), url.group(1).strip())
    return out


def _call_page(page_of, page: int, url: str | None):
    """Call ``page_of`` with the URL when it accepts one.

    Two shapes in the tree: the walk's own callers take ``(page, url)``, and
    older callers/tests take ``(page)``. Asking for one argument when the
    function cannot accept two would break them for a capability they do not
    need, so the arity is discovered once per call.
    """
    if url:
        try:
            return page_of(page, url)
        except TypeError:
            pass
    return page_of(page)


def walk_pages(page_of, *, page_size: int,
               max_pages: int = MAX_LISTING_PAGES) -> PagedRows:
    """Read a listing from page 1 to its end, following ``rel="next"``.

    ``page_of(n)`` returns ``(raw_row_count, rows, headers)`` for one page; the
    caller owns HTTP and normalisation. The walk stops on the first of:

    * **no ``rel="next"`` and a short page** - the listing ended. ``complete``
      is True; this is the only bare fact that proves an end.
    * **no ``rel="next"`` and a full page** - ambiguous, so the next page is
      read once. A full page is never by itself proof that the listing ended;
      that inference is what silently truncated 200-row listings.
    * **``max_pages`` reached** - the prefix is real but not the whole listing:
      ``complete=False``, and the reason says so.

    Any failure raises :class:`PageFetchFailed`; nothing already collected is
    returned, because a partial listing that looks whole is the defect.
    """
    page_size = max(1, int(page_size or 1))
    budget = max(1, int(max_pages or 1))
    rows: list[dict] = []
    pages: list[dict] = []
    seen: set[int] = set()
    reason = ""
    complete = False

    # Page 1 is asked by number; every later page by the URL the server named.
    # Past GitHub's page-number limit the next link carries ``after=<cursor>``
    # and asking for ``page=11`` is a 422 on every large repository (measured
    # on three public repos), so the URL — not ``page + 1`` — is the only
    # supported way forward.
    page, url = 1, None
    while True:
        if len(pages) >= budget:
            reason = (f"max_pages={budget} reached at page {page}: the listing "
                      f"may continue")
            break
        if page in seen:
            raise SourceError(f"Link loops back to page {page}")
        seen.add(page)
        try:
            count, page_rows, headers = _call_page(page_of, page, url)
        except Exception as exc:
            raise PageFetchFailed(page, exc) from exc
        rows.extend(page_rows)
        pages.append({"page": page, "rows": int(count), "status": "ok",
                      **({"via": "link-url"} if url else {})})

        urls = link_urls(headers)
        nxt = link_pages(headers).get("next")
        next_url = urls.get("next")
        if nxt is not None and nxt <= page:
            raise SourceError(
                f"Link on page {page} points back to page {nxt}: "
                f"the listing would loop")
        if nxt is not None or next_url:
            page, url = (nxt if nxt is not None else page + 1), next_url
            continue
        if int(count) < page_size:
            # A short page that names no next page is the one bare fact that
            # proves the end. A **full** page proves nothing either way, which
            # is why an ambiguous one is followed once more instead of assumed
            # to be the last.
            complete = True
            reason = f"page {page} was short: the listing ended"
            break
        page, url = page + 1, None
    return PagedRows(rows, complete=complete, pages=pages, reason=reason)
