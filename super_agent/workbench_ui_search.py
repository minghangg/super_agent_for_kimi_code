"""Global search over the local ledger (#152 F1).

Why this module exists
----------------------
「我记得有个 #124 的单」 and 「这个 session key 是谁」 are answered entirely by
files on this machine: ``index.json`` (routes, frames, assignments) and
``ledger.jsonl`` (the append-only delivery record). Nothing here calls GitHub,
so a search costs one file read and cannot be rate-limited, and a term that is
absent really is absent from what this deployment knows.

Three rules, each a hard criterion of the dispatch:

* **A search says which axis it used.** A bare number is searched as an issue
  number *and* as a comment id, and the answer says how many of each; a page that
  merged them would report a cid match as 「这张单」.
* **An unreadable source is a sentence, not zero hits.** ``ledger.jsonl``'s live
  copy has one undecodable line; the reader counts it, and the search carries the
  count forward so "0 matches" can never mean "0 lines read".
* **A missing match is distinguished from a search that did not run.** Every
  source reports ``{ok, scanned, problem}``, and the page prints the reason.

Nothing is written and no row is fetched.
"""
from __future__ import annotations

from pathlib import Path

from . import issuekey, timefmt, workbench_ui_config
from . import workbench_index as index_mod
from . import workbench_ledger_io as ledger_io

#: The append-only delivery record, inside the runtime root.
LEDGER_NAME = ledger_io.LEDGER_NAME

#: How many rows one search prints, per source.
LIMIT = 50

#: Fields of an index record that carry a comment id.
CID_FIELDS = ("comment_id", "delivery_comment_id", "input_comment_id",
              "review_comment_id", "last_review_comment_id", "notification_action_id")

#: Fields of a ledger row that name who did the work.
LEDGER_WHO = ("who", "role", "session", "task")


def search_view(insp: dict, query: str = "") -> dict:
    """The registry row's view: F1 for ``?q=``."""
    from . import workbench_ui_query as query_mod

    return search(insp, query_mod.value(query, "q"))


def search(insp: dict, text, *, now=None) -> dict:
    """F1: matches for a term across the index and the ledger."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg = Path(ev["config_path"])
    doc, _problem = workbench_ui_config.document(cfg)
    query = str(text or "").strip().lstrip("#")
    out = {"ok": True, "warnings": list(insp.get("warnings") or []),
           "root": str(root), "query": query, "axes": [], "matches": [],
           "counts": {}, "sources": [], "truncated": 0}
    if not query:
        return out
    out["axes"] = axes(query)
    index_doc = index_mod.document(root, doc, cfg)
    rows, source = index_matches(index_doc, query, out["axes"])
    out["sources"].append(source)
    out["matches"].extend(rows)
    ledger_rows, ledger_source = ledger_matches(root, doc, cfg, query, out["axes"])
    out["sources"].append(ledger_source)
    out["matches"].extend(ledger_rows)
    out["matches"].sort(key=_order)
    out["counts"] = {axis: sum(1 for row in out["matches"] if axis in row["axes"])
                     for axis in out["axes"]}
    out["truncated"] = max(0, len(out["matches"]) - LIMIT)
    out["matches"] = out["matches"][:LIMIT]
    return out


def axes(query: str) -> list[str]:
    """Which axes a term can be searched on. A number is all three of issue/cid.

    ``owner/repo#N`` carries a repository, so it is only an issue key: the same
    digits as a comment id would match somebody else's comment.
    """
    repo, number = issuekey.split_key(query)
    if number is not None:
        return ["issue"] if repo else ["issue", "cid"]
    return ["session"]


def index_matches(index_doc: dict, query: str, which: list[str]
                  ) -> tuple[list[dict], dict]:
    """Matches inside ``index.json``, at any depth.

    Recursive through :func:`workbench_index.walk`, because a comment id lives in
    three shapes and the shallow read missed 22% of them:

    * a record's own field (``routes[*].comment_id``);
    * a list inside a record (``issues[…].needs_person[].comment_id``);
    * the key of a table (``needs_person_resolved``'s ``<thread>|<cid>``).

    A nested dict carries no thread of its own, so it inherits the nearest
    ancestor's — which is how a cid finds the issue it belongs to.
    """
    if not index_doc["ok"]:
        return [], {"name": "index", "label": index_doc["path"] or "index.json",
                    "ok": False, "scanned": 0, "problem": index_doc["problem"]}
    raw = index_doc["raw"]
    repo, number = issuekey.split_key(query)
    rows: list[dict] = []
    scanned = 0
    cids = 0
    for node in index_mod.walk(raw):
        scanned += 1
        if number is not None:
            cids += sum(1 for value in _cid_candidates(node)
                        if _int_or_none(value) is not None)
        hit = _record_hit(node, query, repo, number, which)
        if hit:
            rows.append(hit)
    rows = _collapse(rows)
    return rows, {"name": "index", "label": index_doc["path"], "ok": True,
                  "scanned": scanned, "cids": cids, "problem": ""}


def _collapse(rows: list[dict]) -> list[dict]:
    """One row per thread for an issue hit; cid hits stay as they are.

    Searching ``81`` matched 52 records — four assignments, thirteen routes and
    every frame — so a raw list answers 「这张单在哪」 with a wall of its own
    rows. The question is which issues carry the number, so the issue axis
    collapses to one row per thread, and ``tables`` records every table it
    appeared in.

    **The shown row is one record, taken whole.** When a newer event arrives the
    row moves *with* it — ``at``, ``table``, ``key``, ``path``, ``cid`` and
    ``excerpt`` all come from that same record. Updating only the time gave a row
    that said 「11-27 有 assignments 活动」 about an assignment last touched 11-21
    (QA 7290584972: 15 of 78 issue rows), which is 硬判据 4's failure in another
    costume — A's name printed against B's time.
    """
    out: list[dict] = []
    by_thread: dict[str, dict] = {}
    for row in rows:
        if row["axes"] == ["issue"] and row["thread"]:
            kept = by_thread.get(row["thread"])
            if kept is None:
                kept = dict(row, tables=[row["table"]], newest=_epoch(row["at"]))
                by_thread[row["thread"]] = kept
                out.append(kept)
                continue
            if row["table"] not in kept["tables"]:
                kept["tables"].append(row["table"])
            moment = _epoch(row["at"])
            if moment > kept["newest"]:
                # The whole record wins, not just its timestamp: name and time
                # must have one source or the row is a lie about one of them.
                kept.update({field: row[field]
                             for field in ("at", "at_local", "table", "key",
                                           "path", "cid", "excerpt")
                             if field in row})
                kept["newest"] = moment
            continue
        out.append(dict(row, tables=[row["table"]]))
    return out


def _epoch(stamp) -> float:
    """Sortable instant; a stamp that will not parse sorts before every other."""
    moment = timefmt.instant(stamp)
    return moment.timestamp() if moment else float("-inf")


def _cid_candidates(node) -> list:
    """Every comment id one node carries: its fields, its list, and its key.

    ``delivery_cids`` is a list of ids; the record's key carries one too when it
    has the engine's ``<thread>|<cid>`` shape. ``last_comment_id`` lives only on
    ``issues`` rows, which is where 41 of the 152 unreachable ids were.
    """
    rec = node.rec
    values = [rec.get(field) for field in CID_FIELDS]
    values.append(rec.get("last_comment_id"))
    values.append(index_mod.key_comment_id(node.key))
    values.extend(list(rec.get("delivery_cids") or []))
    return values


def _record_hit(node, query: str, repo: str, number: int | None,
                which: list[str]) -> dict | None:
    """``None``, or one match row saying which axes it hit on.

    An ``issue`` hit needs a node that **names** the issue: its own ``thread``
    field, a top-level table keyed by the thread, or an ``issue`` number field on
    such a node. Without that floor the nested entries of an issue
    (``needs_person[3]``) would each report 「这张单」 again, turning one match
    into a page of them. A ``cid`` hit has no such restriction — reading nested
    records is the whole point.
    """
    hit_axes = []
    if "issue" in which and number is not None and _names_issue(node, number, repo):
        hit_axes.append("issue")
    if ("cid" in which and number is not None
            and any(_int_or_none(item) == number for item in _cid_candidates(node))):
        hit_axes.append("cid")
    if ("session" in which and query
            and query in str(node.rec.get("session_key") or "")):
        hit_axes.append("session")
    if not hit_axes:
        return None
    at = node.rec.get("at") or node.rec.get("updated_at") or node.rec.get("t") or ""
    return {"where": "index", "table": node.table, "thread": node.thread,
            "at": str(at), "at_local": timefmt.local(at),
            "cid": _int_or_none(node.rec.get("comment_id")
                                or index_mod.key_comment_id(node.key)),
            "axes": hit_axes, "key": node.path, "path": node.path,
            "excerpt": _excerpt(node.table, node.rec)}


def _names_issue(node, number: int, repo: str) -> bool:
    """Whether this node is *about* issue ``number`` rather than inside one."""
    named = node.own_thread or (node.path.count("/") == 1 and
                                index_mod.thread_of(node.key))
    if not named:
        return _int_or_none(node.rec.get("issue")) == number and bool(node.own_thread)
    key_repo, key_number = issuekey.split_key(named)
    if repo and key_repo != repo:
        return False
    return key_number == number


def ledger_matches(root: Path, doc: dict, cfg, query: str, which: list[str]
                   ) -> tuple[list[dict], dict]:
    """Matches inside ``ledger.jsonl``, with the undecodable-line count kept.

    Only the ``session`` axis is searched here: a ledger row's ``issue`` field
    names an issue inside its own ``repo``, and matching digits across projects
    would hand back another project's history under this one's question.
    """
    found = workbench_ui_config.runtime_file(root, doc, cfg, LEDGER_NAME)
    label = workbench_ui_config.relative_to_root(found, root) if found else ""
    if found is None:
        return [], {"name": "ledger", "label": LEDGER_NAME, "ok": False,
                    "scanned": 0,
                    "problem": f"找不到 {LEDGER_NAME}：查过声明目录与 data/、state/"}
    try:
        rows, problems, _blank = ledger_io.read_rows(found)
    except OSError as exc:
        return [], {"name": "ledger", "label": label, "ok": False, "scanned": 0,
                    "problem": str(exc)}
    out = []
    if "session" in which and query:
        for row in rows:
            if query in " ".join(str(row.get(field) or "") for field in LEDGER_WHO):
                out.append({
                    "where": "ledger", "table": "ledger", "thread": "",
                    "at": str(row.get("t") or ""),
                    "at_local": timefmt.local(row.get("t")),
                    "cid": None, "axes": ["session"], "key": "",
                    "excerpt": " · ".join(str(row.get(field) or "")
                                         for field in ("who", "task", "act"))[:160],
                })
    return out, {"name": "ledger", "label": label, "ok": True,
                 "scanned": len(rows), "skipped": len(problems),
                 "problem": (_skipped(problems) if problems else "")}


def _skipped(problems: list[dict]) -> str:
    first = problems[0]
    return (f"{len(problems)} 行不可解析（未计入结果）：第 {first.get('line')} 行 "
            f"{first.get('reason')}")


def _excerpt(name: str, rec: dict) -> str:
    """A short reading of the record, from the fields that mean something."""
    if name == "routes" or name == "supervisor_routes":
        pieces = [f"verdict={rec.get('verdict') or '?'}"]
        if rec.get("refused"):
            pieces.append("被拒")
        if rec.get("ok") is False:
            pieces.append("未送出")
        return "，".join(pieces)
    for field in ("reason", "text", "detail", "status", "verdict", "kind", "note"):
        value = str(rec.get(field) or "")
        if value:
            return value[:160]
    return ""


def _order(row: dict) -> tuple:
    moment = timefmt.instant(row.get("at"))
    return (moment is None, -(moment.timestamp()) if moment else 0.0)


def _int_or_none(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


__all__ = ["CID_FIELDS", "LEDGER_NAME", "LIMIT", "axes", "index_matches",
           "ledger_matches", "search"]
