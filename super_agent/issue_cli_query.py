"""Read-only query commands for ``issue_cli``: show / comments / list.

Why this module exists
----------------------
``issue_cli.py`` crossed its size baseline (1284 physical / 1065 code, gate
+30) when the ``comments`` subcommand landed (2026-12-01, +48/+37). The three
read-only queries are one cohesive group - they only read, never write, and
share nothing with the write commands but the HTTP helpers - so they move
here. ``issue_cli`` imports this module lazily inside the parser builder to
avoid a circular import.
"""
from __future__ import annotations

from .issue_cli import _call, _repo, _rows


def cmd_show(args, ctx) -> int:
    repo = _repo(args.project, ctx.projects, allowlist=getattr(ctx, "allowlist", None))
    out = _call("GET", f"/repos/{repo}/issues/{args.issue}", **ctx.call) or {}
    print(f"#{out.get('number')} [{out.get('state')}] {out.get('title')}")
    print("labels:", ", ".join(str(x.get("name")) for x in out.get("labels", [])) or "-")
    body = (out.get("body") or "").strip()
    print(body[: args.chars] + ("…" if len(body) > args.chars else ""))
    return 0


def cmd_comments(args, ctx) -> int:
    """List an issue's comments as one line each: time, cid, first line.

    Exists because hunting a cid with repeated full-body fetches is the
    slowest possible read (2026-12-01: a worker burned 20+ turns on it).
    ``--grep`` filters on the body, ``--last`` caps the count, ``--full``
    prints matching bodies instead of one-liners.
    """
    repo = _repo(args.project, ctx.projects, allowlist=getattr(ctx, "allowlist", None))
    rows = _call("GET", f"/repos/{repo}/issues/{args.issue}/comments?per_page=100",
                 **ctx.call) or []
    if args.grep:
        rows = [r for r in rows if args.grep in (r.get("body") or "")]
    if args.last:
        rows = rows[-args.last:]
    for r in rows:
        first = (r.get("body") or "").strip().splitlines()
        head = (first[0] if first else "")[:100]
        print(f"{(r.get('created_at') or '')[:16]} {r.get('id')} {head}")
        if args.full:
            print((r.get("body") or "")[: args.chars])
            print("---")
    print(f"({len(rows)} comments)")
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
