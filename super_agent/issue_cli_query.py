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

from .issue_cli import _call, _repo, _rows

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


def cmd_comments(args, ctx) -> int:
    """List an issue's comments as one line each: time, cid, first line.

    Exists because hunting a cid with repeated full-body fetches is the
    slowest possible read (2026-12-01: a worker burned 20+ turns on it).
    ``--grep`` filters on the body, ``--last`` caps the count, ``--full``
    prints matching bodies instead of one-liners. The closing line carries the
    printed body bytes (R5) so "is there more" is answerable without a rerun.
    """
    repo = _repo(args.project, ctx.projects, allowlist=getattr(ctx, "allowlist", None))
    rows = _call("GET", f"/repos/{repo}/issues/{args.issue}/comments?per_page=100",
                 **ctx.call) or []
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
    return 0


def cmd_list(args, ctx) -> int:
    repo = _repo(args.project, ctx.projects, allowlist=getattr(ctx, "allowlist", None))
    rows = _call("GET", f"/repos/{repo}/issues?state={args.state}&per_page={args.limit}",
                 **ctx.call)
    for row in _rows(rows):
        if "pull_request" in row:
            continue
        labels = ",".join(str(x.get("name")) for x in row.get("labels", [])) or "-"
        print(f"#{row['number']:>4} [{labels}] {row['title'][:70]}")
    return 0
