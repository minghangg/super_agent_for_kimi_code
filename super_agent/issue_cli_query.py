"""Read-only query commands for ``issue_cli``: show / comments / list.

Why this module exists
----------------------
``issue_cli.py`` crossed its size baseline (1284 physical / 1065 code, gate
+30) when the ``comments`` subcommand landed (2026-12-01, +48/+37). The three
read-only queries are one cohesive group - they only read, never write, and
share nothing with the write commands but the HTTP helpers - so they move
here. ``issue_cli`` imports this module lazily inside the parser builder to
avoid a circular import.

Why the output says how much it dropped (#186)
----------------------------------------------
A bare ``…`` at the cut reads as "the sentence ended", not "there are 14 KB
you cannot see": #110 lost 85.5% of its body and the visible part still read
as complete. Every place that shortens a body now names the total, in bytes
(the unit ``wc -c`` reports, so a redirected file can be compared directly).
"""
from __future__ import annotations

from . import issue_transport
from .github.errors import SourceError
from .github.pagination import PageFetchFailed, walk_pages
from .issue_cli import _call, _repo, _rows
from .paged_walk import newest_rows

#: The page-level read seam (P4-4). ``_call`` returns the body alone, which
#: cannot paginate: the walk needs the ``Link`` header of the same response.
#: Tests replace this name; production reads through the real transport.
_page_call = issue_transport.call_page

#: Comments and issues both cap at the API maximum; the walk needs it to tell a
#: short page (the listing ended) from a full one (it may continue).
PER_PAGE = 100

#: Pages one listing read may spend. Matches the shared walk's ceiling.
MAX_PAGES = 50

#: Exit code when a listing was not read to its end. Not 0: a caller piping the
#: output to a file must be able to see that the file is not the whole listing.
EXIT_INCOMPLETE = 1

#: How many comment first lines a ``--grep`` miss shows as a way back in.
_HEAD_SAMPLE = 5

#: ``show --chars`` default (#186 R2): 1,200 cut 85.5% off the largest body
#: measured (16,987 bytes at #110) and said so with a bare ``…``. 20,000 covers
#: every issue measured. Lives here, next to the code that honours it, so the
#: parser imports one name instead of repeating the number and its reason.
SHOW_CHARS_DEFAULT = 20000


def _nbytes(text: str) -> int:
    """UTF-8 length, the unit ``wc -c`` and a shell reader both use."""
    return len(text.encode("utf-8"))


def cmd_show(args, ctx) -> int:
    repo = _repo(args.project, ctx.projects, allowlist=getattr(ctx, "allowlist", None))
    out = _call("GET", f"/repos/{repo}/issues/{args.issue}", **ctx.call) or {}
    print(f"#{out.get('number')} [{out.get('state')}] {out.get('title')}")
    print("labels:", ", ".join(str(x.get("name")) for x in out.get("labels", [])) or "-")
    body = (out.get("body") or "").strip()
    if len(body) <= args.chars:
        print(body)
        return 0
    # R1: name the loss and the flag that removes it. Truncation itself is kept
    # as the caller's choice -- ``--chars`` is how a caller asks for less.
    shown = body[: args.chars]
    total = _nbytes(body)
    print(shown)
    print(f"\n… [截断：共 {total} 字节，已显示 {_nbytes(shown)} 字节；"
          f"全文加 --chars {total}]")
    return 0


def _grep_miss(grep: str, all_rows: list[dict]) -> None:
    """R3: ``(0 comments)`` looked exactly like "this issue has no comments".

    A miss now says so, counts what the issue does hold, and shows the recent
    first lines so the caller can see the subject is there under other words.
    An empty issue says that instead: "0 of 0" would be the same ambiguity one
    level down.

    Everything goes to **stdout**, including the advice (#186 QA round 1, P0).
    The reader this serves redirects to a file -- ``> f.txt 2>/dev/null`` is the
    posture R4 asks for -- and a hint on stderr is discarded by exactly the
    caller who needs it. Same rule as the truncation notice: a warning about
    lost content must survive the same redirection as the content.
    """
    if not all_rows:
        print(f"[提示] --grep {grep!r} 没命中：本单没有任何评论。")
        return
    heads = []
    for row in all_rows[-_HEAD_SAMPLE:]:
        lines = (row.get("body") or "").strip().splitlines()
        heads.append((lines[0] if lines else "")[:40])
    print(f"[提示] --grep {grep!r} 没命中：本单共 {len(all_rows)} 条评论，"
          f"没有一条含该串。")
    print(f"[提示] 最近 {len(heads)} 条首行：" + " | ".join(heads))
    print("[提示] 先确认这个 cid 属于哪张单；或去掉 --grep 重跑看全部首行。")


def _fetch_page(path: str, ctx, *, page: int):
    """``(raw_row_count, rows, headers)`` for one page of ``path``.

    A transport failure becomes a :class:`SourceError` carrying the original
    text: the walk turns it into ``PageFetchFailed`` with the page number, and
    the fault classifier still reads a timeout as transient.
    """
    sep = "&" if "?" in path else "?"
    try:
        read = _page_call("GET", f"{path}{sep}per_page={PER_PAGE}&page={page}",
                          **ctx.call)
    except SystemExit as exc:
        raise SourceError(str(exc)) from exc
    body = read.body if read is not None else None
    rows = _rows(body)
    return len(rows), rows, dict(getattr(read, "headers", {}) or {})


def _fetch_page_url(url: str, ctx):
    """One page by the absolute URL the server named in ``rel="next"``.

    Past GitHub's page-number limit the next link carries an ``after=`` cursor
    and asking for ``page=11`` is a 422 (measured on three public repos). The
    walk therefore hands us the URL; this reads it without rebuilding a query.
    """
    try:
        read = _page_call("GET", url, **ctx.call)
    except SystemExit as exc:
        raise SourceError(str(exc)) from exc
    body = read.body if read is not None else None
    rows = _rows(body)
    return len(rows), rows, dict(getattr(read, "headers", {}) or {})


def _warn_incomplete(text: str) -> None:
    """A listing that was not read to its end says so, on **stdout**.

    The reader this serves redirects stdout and drops stderr (same reason as
    :func:`_grep_miss`), so a warning on stderr would vanish for exactly the
    caller who is about to treat the file as the whole answer.
    """
    print(f"[警告] {text}")


def cmd_comments(args, ctx) -> int:
    """List an issue's comments as one line each: time, cid, first line.

    Exists because hunting a cid with repeated full-body fetches is the
    slowest possible read (2026-12-01: a worker burned 20+ turns on it).
    ``--grep`` filters on the body, ``--last`` caps the count, ``--full``
    prints matching bodies instead of one-liners. The closing line carries the
    printed body bytes (R5) so "is there more" is answerable without a rerun.

    The endpoint is oldest-first and only ``Link`` says where it ends (P4-4),
    so ``--last K`` reads back from ``rel="last"`` instead of slicing page 1,
    and ``--grep`` reads the whole history. ``--first-page-only`` is the one
    way to ask for less, and it says so in the output.
    """
    repo = _repo(args.project, ctx.projects, allowlist=getattr(ctx, "allowlist", None))
    path = f"/repos/{repo}/issues/{args.issue}/comments"

    def page_of(n: int, url: str | None = None):
        return _fetch_page_url(url, ctx) if url else _fetch_page(path, ctx, page=n)

    # ``--grep`` needs the whole history, so it wins over ``--last`` for the
    # walk: the window is applied after filtering, as it always was. Without
    # ``--grep`` a window of K rows is the answer itself, so reading back from
    # the last page is enough and the answer is whole when K rows arrived.
    want_all = not args.last or bool(args.grep)
    first_only = bool(getattr(args, "first_page_only", False))
    walked = None
    if first_only:
        _count, rows, _headers = page_of(1)
        whole = False
    else:
        try:
            walked = newest_rows(page_of, count=0 if want_all else args.last,
                                 page_size=PER_PAGE, max_pages=MAX_PAGES)
        except PageFetchFailed as exc:
            _warn_incomplete(f"评论没有读完（{exc}）：结果不完整，不作结论。")
            return EXIT_INCOMPLETE
        rows = list(walked)
        whole = walked.pagination_complete

    all_rows = rows
    if args.grep:
        rows = [r for r in rows if args.grep in (r.get("body") or "")]
        if args.last:
            rows = rows[-args.last:]
    if args.grep and not rows:
        _grep_miss(args.grep, all_rows)
    for r in rows:
        body = r.get("body") or ""
        first = body.strip().splitlines()
        head = (first[0] if first else "")[:100]
        print(f"{(r.get('created_at') or '')[:16]} {r.get('id')} {head}")
        if args.full:
            print(body[: args.chars])
            if len(body) > args.chars:
                # Same reason as R1: a silent cut reads as the end of the text.
                print(f"… [本条截断：共 {_nbytes(body)} 字节；全文加 --chars {_nbytes(body)}]")
            print("---")
    total = sum(_nbytes(r.get("body") or "") for r in rows)
    print(f"({len(rows)} comments, {total} 字节)")
    if first_only:
        _warn_incomplete("只读了第 1 页（--first-page-only）：更早的评论未读，"
                         "这一页是最旧的一批，不是最新 K 条。")
        return EXIT_INCOMPLETE
    if want_all and not whole:
        _warn_incomplete(f"评论列表未读完（{walked.stop_reason}）："
                         f"已读 {len(all_rows)} 条，可能不是全部。")
        return EXIT_INCOMPLETE
    if not want_all and len(all_rows) < args.last and not whole:
        _warn_incomplete(f"只读到 {len(all_rows)} 条评论，不足 --last {args.last}："
                         f"{walked.stop_reason}")
        return EXIT_INCOMPLETE
    return 0


def cmd_list(args, ctx) -> int:
    """``--limit N`` caps **output**, not the request (P4-4).

    Asking the API for ``per_page=N`` and stopping there made a 205-issue
    repository look like an N-issue one. The listing is read to its end
    through ``Link``, then ``--limit`` decides how many lines to print; a walk
    that could not finish says so and exits non-zero instead of presenting the
    prefix as the listing.
    """
    repo = _repo(args.project, ctx.projects, allowlist=getattr(ctx, "allowlist", None))
    path = f"/repos/{repo}/issues?state={args.state}"

    def page_of(n: int, url: str | None = None):
        return _fetch_page_url(url, ctx) if url else _fetch_page(path, ctx, page=n)

    try:
        walked = walk_pages(page_of, page_size=PER_PAGE, max_pages=MAX_PAGES)
    except PageFetchFailed as exc:
        _warn_incomplete(f"单列表没有读完（{exc}）：结果不完整，不作结论。")
        return EXIT_INCOMPLETE
    rows = [row for row in walked.rows if "pull_request" not in row]
    printed = 0
    for row in rows:
        if printed >= max(0, int(args.limit)):
            break
        labels = ",".join(str(x.get("name")) for x in row.get("labels", [])) or "-"
        print(f"#{row['number']:>4} [{labels}] {row['title'][:70]}")
        printed += 1
    if not walked.complete:
        _warn_incomplete(f"列表未读完（{walked.reason}）：共读到 {len(rows)} 张单，"
                         f"输出 {printed} 行，不是全部。")
        return EXIT_INCOMPLETE
    if len(rows) > printed:
        print(f"(共 {len(rows)} 张单，按 --limit {args.limit} 输出 {printed} 行)")
    return 0
