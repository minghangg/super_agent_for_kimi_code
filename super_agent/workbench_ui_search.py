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
    """Matches inside ``index.json``; one row per record that matched."""
    if not index_doc["ok"]:
        return [], {"name": "index", "label": index_doc["path"] or "index.json",
                    "ok": False, "scanned": 0, "problem": index_doc["problem"]}
    raw = index_doc["raw"]
    repo, number = issuekey.split_key(query)
    rows: list[dict] = []
    scanned = 0
    for name in _tables(raw):
        table, _problem = index_mod.table(raw, name)
        for key, rec in sorted((table or {}).items()):
            if not isinstance(rec, dict):
                continue
            scanned += 1
            hit = _record_hit(name, str(key), rec, query, repo, number, which)
            if hit:
                rows.append(hit)
    return rows, {"name": "index", "label": index_doc["path"], "ok": True,
                  "scanned": scanned, "problem": ""}


def _cid_candidates(rec: dict) -> list:
    """Every comment id one record carries: the named fields and the list."""
    values = [rec.get(field) for field in CID_FIELDS]
    return values + list(rec.get("delivery_cids") or [])


def _tables(raw: dict) -> list[str]:
    """Every table in the document, so a new one is searched without an edit."""
    return [name for name, value in sorted(raw.items()) if isinstance(value, dict)]


def _record_hit(name: str, key: str, rec: dict, query: str, repo: str,
                number: int | None, which: list[str]) -> dict | None:
    """``None``, or one match row saying which axes it hit on."""
    thread = str(rec.get("thread") or key)
    hit_axes = []
    if "issue" in which and number is not None:
        on_thread = (issuekey.split_key(thread)[1] == number
                     or _int_or_none(rec.get("issue")) == number)
        if on_thread:
            hit_axes.append("issue")
        elif repo and issuekey.split_key(thread)[0] != repo:
            return None
    if ("cid" in which and number is not None
            and any(_int_or_none(item) == number for item in _cid_candidates(rec))):
        hit_axes.append("cid")
    if "session" in which and query and query in str(rec.get("session_key") or ""):
        hit_axes.append("session")
    if not hit_axes:
        return None
    return {"where": "index", "table": name, "thread": thread,
            "at": str(rec.get("at") or rec.get("updated_at") or ""),
            "at_local": timefmt.local(rec.get("at") or rec.get("updated_at")),
            "cid": _int_or_none(rec.get("comment_id")),
            "axes": hit_axes, "key": key, "excerpt": _excerpt(name, rec)}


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
    if name == "routes":
        pieces = [f"verdict={rec.get('verdict') or '?'}"]
        if rec.get("refused"):
            pieces.append("被拒")
        if rec.get("ok") is False:
            pieces.append("未送出")
        return "，".join(pieces)
    for field in ("text", "detail", "status", "verdict", "kind", "note"):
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
