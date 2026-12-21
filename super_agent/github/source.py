"""GitHub source backends (was ``github_source.py``, #134); HTTP via :mod:`.client`."""
from __future__ import annotations

import urllib.parse

from .. import flow as flow_mod
from .. import markers
from ..paged_comments import (PagedBatch, PagedComments, comments_from,
                             paged_batch, paged_result, walk_complete)
from ..paged_walk import link_last_page, locate_last_page, walk_listing
from . import client
from . import token as token_mod
from .cached import CachedLiveSource
from .errors import SourceError
from .fixture import FixtureSource  # noqa: F401
from . import pagination as paged_mod
from .pagination import walk_pages

API = "https://api.github.com"
PER_PAGE = 100


class LiveSource:
    """Public GitHub REST, GET-only."""

    #: Rows per page; the "short page ends the listing" rule reads this.
    page_size = PER_PAGE

    def __init__(self, repo: str, *, token: str | None = None, timeout_s: float = 15.0,
                 on_hold_labels: list[str] | tuple[str, ...] | None = None):
        if not repo or "/" not in repo:
            raise SourceError("github.repo must be 'owner/name' for source=live")
        self.repo = repo
        if token is not None:
            self.token = token
        else:
            # The env var alone is not enough (#134): the scheduled task has no
            # GITHUB_TOKEN, and an anonymous read of a private repo is a 404,
            # which the engine turned into a permanent read.paused.
            self.token = token_mod.read_token_or_empty()
        self.timeout_s = timeout_s
        self.on_hold_labels = tuple(
            str(x) for x in (on_hold_labels or ()) if str(x or "").strip())
        self._labels_by_issue: dict[int, list] = {}
        #: Set by :meth:`issues_with_labels`: every open issue was read.
        self._listing_complete = False
        #: Set beside it: the listing was complete but ``limit`` cut the answer.
        self._listing_truncated = False
        self._listing_pages: list[dict] = []
        self._listing_reason = ""
        #: Headers of the last :meth:`_get` response. ``_get`` is the override
        #: seam and returns the payload alone; the listing walk needs that
        #: response's ``Link``, so it is parked here and ``_issue_page`` reads
        #: it right after the call. No headers means "one page".
        self._last_headers: dict = {}
        #: True when the last listing came back entirely as 304 revalidations,
        #: i.e. the bytes were already on disk (P7-3). Reset per listing so a
        #: cached round cannot lend its flag to a fresh one.
        self._listing_cached_pages = False

    def _get_with_headers(self, path: str, query: dict | None = None):
        """``(payload, headers)``: the same GET, keeping the response headers.

        A 304 revalidation still yields the cached ``Link``: that header is how
        the walk learns the page count, and a live 304 carries none.
        """
        url = API + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        req_headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "super-agent-engine",
        }
        if self.token:
            req_headers["Authorization"] = f"Bearer {self.token}"
        try:
            resp = client.get(url, headers=req_headers, timeout_s=self.timeout_s)
        except client.HttpError as exc:
            # Keep the cause attached: "TimeoutError" alone loses which host
            # and which proxy timed out. The string is unchanged for readers.
            if exc.status:
                raise SourceError(
                    f"GitHub {exc.status} on {path}: {exc.detail}") from exc
            raise SourceError(f"{exc.kind}: {exc.detail}") from exc
        # P7-3: ``from_cache`` is True only when the server answered 304, so the
        # bytes this call returns are the ones already on disk. The flag is
        # accumulated per page and consumed by ``listing_from_cache()``.
        if getattr(resp, "from_cache", False):
            self._listing_cached_pages = True
        return resp.body, dict(resp.headers)

    def _get(self, path: str, query: dict | None = None):
        """The payload of one GET; headers are parked in ``_last_headers``.

        The walk needs the ``Link`` of that same response, so :meth:`_issue_page`
        clears the field before each call: a stale header is never read as this
        one's.
        """
        body, headers = self._get_with_headers(path, query)
        self._last_headers = dict(headers or {})
        return body

    def issues(self, limit: int = 20) -> list[int]:
        """Open issues that are not held, newest first, capped at ``limit``.

        The fetch asks for the API maximum, not ``limit``: held issues are
        filtered after the fetch, and the walk follows ``Link`` to the end
        before ``limit`` applies. ``on_hold_labels`` is a set-membership test
        on returned labels; empty means no filter (fail open).
        """
        return self.issues_with_labels(limit)[0]

    def issues_with_labels(self, limit: int = 20) -> tuple[list[int], dict]:
        """``(issue numbers, {number: labels})`` from the **whole** listing.

        ``limit`` caps only what this call consumes. Labels ride along because
        the caller caches them for ``flow()``, and the dict holds the whole
        listing. Both flags are cleared before the walk, so a failed round
        cannot inherit the previous round's completeness.
        """
        self._listing_complete = False
        self._listing_truncated = False
        self._listing_cached_pages = False
        rows, complete = self._get_listing()
        held = set(self.on_hold_labels)
        out, labels = [], {}
        eligible = 0
        for row in rows:
            if not isinstance(row, dict) or not row.get("number"):
                continue
            if row.get("pull_request") is not None:
                continue
            number = int(row["number"])
            labels[number] = list(row.get("labels") or [])
            self._labels_by_issue[number] = labels[number]
            if held:
                names = {str((x or {}).get("name") or "")
                         for x in (row.get("labels") or []) if isinstance(x, dict)}
                if names & held:
                    continue
            eligible += 1
            if len(out) < int(limit):
                out.append(number)
        self._listing_complete = complete
        self._listing_truncated = complete and eligible > len(out)
        return out, labels

    def _get_listing(self) -> tuple[list, bool]:
        """``(rows, complete)`` for the whole open-issue listing.

        ``complete`` means the walk followed ``Link`` to the end. A page that
        fails mid-walk raises instead of returning partial pages: page 1 after
        a dead page 2 is an unread listing, not a shorter one.
        """
        self._listing_pages = []
        self._listing_reason = ""
        try:
            walked = walk_pages(self._issue_page, page_size=self.page_size)
        except SourceError as exc:
            self._listing_reason = str(exc)
            raise
        self._listing_pages = walked.pages
        self._listing_reason = walked.reason
        return walked.rows, walked.complete

    def fetch_absolute(self, url: str):
        """``(payload, headers)`` for a server-named URL; injectable seam."""
        return _fetch_absolute(url, token=self.token, timeout_s=self.timeout_s)
    def _issue_page(self, page: int, url: str | None = None) -> tuple[int, list, dict]:
        """``(rows, headers)`` for one page, asked by number or by server URL."""
        body, headers = paged_mod.issue_page(
            page, url, repo=self.repo, page_size=self.page_size,
            get=self._get, token=self.token, timeout_s=self.timeout_s)
        self._last_headers = dict(headers or {})
        if not isinstance(body, list):
            raise SourceError("unexpected issues payload")
        return len(body), body, self._last_headers

    def listing_complete(self) -> bool:
        """Whether the last listing covered every open issue; False before the first."""
        return bool(getattr(self, "_listing_complete", False))

    def listing_from_cache(self) -> bool:
        """Whether the last listing was answered entirely by 304 revalidation.

        True means every page came back ``from_cache``: the listing bytes are the
        ones already on disk, so rewriting the snapshot would produce an
        identical file (P7-3). One live page sets it back to False — a partially
        cached walk still changed what the snapshot holds.
        """
        return bool(getattr(self, "_listing_cached_pages", False))

    def listing_truncated(self) -> bool:
        """Whether the listing was complete but ``limit`` cut the consumed set."""
        return bool(getattr(self, "_listing_truncated", False))

    def listing_pages(self) -> list[dict]:
        """The page entries the last listing walk recorded."""
        return list(getattr(self, "_listing_pages", []) or [])

    def listing_reason(self) -> str:
        """Why the last listing walk stopped (short page, budget, ...)."""
        return str(getattr(self, "_listing_reason", "") or "")

    def flow(self, issue: int) -> str:
        number = int(issue)
        if number not in self._labels_by_issue:
            row = self._get(f"/repos/{self.repo}/issues/{number}")
            if not isinstance(row, dict):
                raise SourceError("unexpected issue payload")
            self._labels_by_issue[number] = list(row.get("labels") or [])
        return flow_mod.from_labels(self._labels_by_issue[number])

    def comments(self, issue: int) -> list[dict]:
        rows = self._get(f"/repos/{self.repo}/issues/{int(issue)}/comments",
                         {"per_page": 100})
        if not isinstance(rows, list):
            raise SourceError("unexpected comments payload")
        out = []
        for row in rows:
            if not isinstance(row, dict) or row.get("id") is None:
                continue
            out.append({
                "id": int(row["id"]),
                "issue": int(issue),
                "body": str(row.get("body") or ""),
                "author": str((row.get("user") or {}).get("login") or ""),
                "created_at": str(row.get("created_at") or ""),
                "session_key": markers.read_session_token(
                    str(row.get("body") or "")),
            })
        return sorted(out, key=lambda c: c["id"])

    def _comment_page(self, issue: int, page: int) -> tuple[int, list[dict], dict]:
        """``(raw row count, normalised rows, headers)``; the page number selects."""
        body, headers = self._get_with_headers(
            f"/repos/{self.repo}/issues/{int(issue)}/comments",
            {"per_page": self.page_size, "page": page})
        if not isinstance(body, list):
            raise SourceError("unexpected comments payload")
        return len(body), self._normalise(body, issue), headers

    def paged(self, issue: int, *, since_id: int = 0,
              max_pages: int = 10) -> list[dict]:
        """One walk; the inference lives in :func:`paged_walk.walk_listing`."""
        return walk_listing(
            lambda page: self._comment_page(issue, page),
            page_size=self.page_size, since_id=since_id, max_pages=max_pages)

    def _locate_last_page(self, issue: int, max_pages: int):
        """Forwarder: how many pages exist, probed as deep as the budget allows."""
        return locate_last_page(lambda page: self._comment_page(issue, page),
                                max_pages, self.page_size)

    @staticmethod
    def _link_last_page(headers: dict) -> int | None:
        """Forwarder: the ``page`` of ``rel="last"``, or None."""
        return link_last_page(headers)

    @staticmethod
    def _normalise(rows: list, issue: int) -> list[dict]:
        out = []
        for row in rows:
            if not isinstance(row, dict) or row.get("id") is None:
                continue
            out.append({
                "id": int(row["id"]),
                "issue": int(issue),
                "body": str(row.get("body") or ""),
                "author": str((row.get("user") or {}).get("login") or ""),
                "created_at": str(row.get("created_at") or ""),
                "session_key": markers.read_session_token(
                    str(row.get("body") or "")),
            })
        return sorted(out, key=lambda c: c["id"])

    def title(self, issue: int) -> str:
        row = self._get(f"/repos/{self.repo}/issues/{int(issue)}")
        return str(row.get("title") or "") if isinstance(row, dict) else ""

    def issue_state(self, issue: int) -> str:
        """``GET /issues/{n}`` and read ``state``; the list endpoint only has open ones."""
        row = self._get(f"/repos/{self.repo}/issues/{int(issue)}")
        if not isinstance(row, dict):
            raise SourceError("unexpected issue payload")
        return str(row.get("state") or "unknown")


class NullSource:
    """``github.source=none``: no issues, no network."""

    def issues(self, limit: int = 20) -> list[int]:
        return []

    def comments(self, issue: int) -> list[dict]:
        return []

    def paged(self, issue: int, *, since_id: int = 0,
              max_pages: int = 10) -> list[dict]:
        """No backend, no listing - and an empty one is not a proof either."""
        return PagedComments((), complete=False, pages=[],
                             reason="no backend configured")

    def title(self, issue: int) -> str:
        return ""

    def flow(self, issue: int) -> str:
        return ""

    def issue_state(self, issue: int) -> str:
        """No backend, no opinion: ``"unknown"`` is never read as closed."""
        return "unknown"


class BrokenSource:
    """Stands in when a source cannot be constructed (missing file, bad repo).

    Construction stays lazy so ``doctor`` reports a failed check, not a traceback.
    """

    def __init__(self, error: str):
        self.error = error

    def issues(self, limit: int = 20) -> list[int]:
        raise SourceError(self.error)

    def comments(self, issue: int) -> list[dict]:
        raise SourceError(self.error)

    def paged(self, issue: int, *, since_id: int = 0,
              max_pages: int = 10) -> list[dict]:
        raise SourceError(self.error)

    def title(self, issue: int) -> str:
        raise SourceError(self.error)

    def issue_state(self, issue: int) -> str:
        raise SourceError(self.error)


def build(cfg: dict):
    gh = cfg.get("github") or {}
    source = gh.get("source") or "none"
    held = gh.get("on_hold_labels") or []
    # One place constructs a backend and configures how it talks to the network.
    client.configure(gh)
    if source == "none":
        return NullSource()
    try:
        if source == "fixture":
            return FixtureSource(gh.get("fixture") or "", on_hold_labels=held)
        if source == "live":
            live = LiveSource(gh.get("repo") or "", on_hold_labels=held)
            if client.policy()["etag_cache"]:
                return CachedLiveSource(
                    live, ttl_s=client.policy()["local_cache_ttl_s"])
            return live
    except SourceError as exc:
        return BrokenSource(str(exc))
    raise SourceError(f"unknown github.source {source!r}")


def new_comments(source, issue: int, cursor: int) -> list[dict]:
    """Comments with ``id > cursor``; the caller persists the new max."""
    return [c for c in source.comments(issue) if int(c["id"]) > int(cursor)]
