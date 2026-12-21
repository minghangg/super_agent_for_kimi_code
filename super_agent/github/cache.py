"""Local full cache for GitHub listings (#134 step 3).

The cache is a read-through mirror, not a second source of truth. A hit replaces
a network read of ``issues()`` or ``comments()``; it never replaces the engine's
collection path. In particular the rows from a cached ``comments()`` still reach
``BoundedBatchQueue.put()``, so #130 backpressure applies to them exactly as it
does to live rows.

Three rules are enforced here, each with a cheap wrong version:

* **write only after success.** An exception writes zero bytes, so a failed
  refresh cannot overwrite a good listing with an empty one;
* **one atomic writer.** All writes go through
  :func:`super_agent.session_map_store.write_atomic`, which is the #129
  ``atomic_replace`` path. A second in-place writer would let a reader see a
  half-written listing;
* **no new config key.** The root comes from ``engine_state_dir()`` with the
  public checkout's ignored ``data/`` as fallback.

``paged()`` is deliberately absent: rebuild must walk real pages (#134 反例 13).
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .. import agent_config
from ..session_map_store import write_atomic

CACHE_DIR = "github_cache"

#: One generation of the listing: issues + labels + meta in a single file, so a
#: reader can never pair this round's numbers with last round's labels (P7-3).
SNAPSHOT_NAME = "snapshot.json"

#: Shape of :data:`SNAPSHOT_NAME`. A reader that does not know the number must
#: fall back to the legacy triple rather than half-understand a new layout.
SNAPSHOT_SCHEMA = 1


def list_page_size() -> int:
    """How many open issues one listing page holds, from the one place that says it.

    Asked rather than restated: the reader uses this number to decide whether the
    snapshot covers every open issue, and two copies drift the moment either
    moves (QA cid 7382519374 P1-2). Imported inside the call because
    ``github.source`` imports this module's sibling ``github.cached`` at module
    level, so a top-level import here is a cycle.
    """
    from .source import PER_PAGE

    return PER_PAGE


def cache_root() -> Path:
    """Where the cache lives: ``<engine-state>/github_cache``."""
    base = agent_config.engine_state_dir()
    if not base:
        base = str(Path(__file__).resolve().parents[2] / "data")
    return Path(base) / CACHE_DIR


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, payload) -> None:
    write_atomic(path, json.dumps(payload, ensure_ascii=False, sort_keys=True))


def read_issues(root: Path | None = None) -> list | None:
    """The last full issues listing, or ``None`` when no good copy exists.

    Kept for callers that only need the last successful snapshot. The live path
    does **not** read it to answer ``issues()``: #134 §3 says the listing is
    refreshed every round, and a cached answer here would freeze the live set.

    Prefers the single-file generation (P7-3); the legacy ``issues.json`` is the
    fallback for a cache written by an older build.
    """
    base = root or cache_root()
    snapshot = read_snapshot(base)
    if snapshot is not None:
        return list(snapshot["issues"])
    payload = _read(base / "issues.json")
    return payload if isinstance(payload, list) else None


def write_issues(rows: list, *, labels: dict | None = None,
                 etags: dict | None = None, root: Path | None = None,
                 complete: bool = True, repo: str = "") -> None:
    """Store the **full** issues listing after a successful network read.

    Callers must pass the whole listing, never a ``limit``-truncated answer:
    ``doctor()`` asks for ``issues(limit=1)``, and letting that one row become
    the snapshot would narrow every later round to a single issue (#134 P0-1).

    ``labels`` is the ``{number: labels}`` map from the same request. It is
    stored beside the numbers so a ``flow()`` answer needs no second request
    (#134 P1-1).

    ``complete`` says whether the listing covers **every** open issue. The live
    source reads one page of 100, so on a repository with more open issues than
    that a reader cannot conclude 「不在这张表里 ⇒ 已关」 — and #178 measured the
    cost of trying: 15 closed issues reported as leftovers.

    **One generation, one file (P7-3).** The three facts used to live in
    ``issues.json``／``labels.json``／``meta.json``, written one after another.
    A reader that arrived between them could pair this round's numbers with last
    round's labels, or read a ``fetched_at`` that did not describe the rows it
    was looking at. They are now also written as a single ``snapshot.json``
    through one atomic rename, and every reader prefers it. The three old files
    are still written, so an older page or an operator's script keeps working;
    nothing new should read them as a set.

    ``count`` is the number of **rows** (open, non-held) and ``page`` is how many
    issues the page actually carried, held ones included: a reader deciding
    completeness compares ``page`` with the page size, because ``count`` would
    answer about the wrong set the moment a deployment holds tickets.
    """
    base = root or cache_root()
    rows = list(rows)
    label_map = {str(k): list(v or []) for k, v in (labels or {}).items()}
    total = {"fetched_at": time.time(), "count": len(rows),
             "page": len(labels or {}), "etags": dict(etags or {}),
             "complete": bool(complete), "repo": str(repo or "")}
    generation = {"schema_version": SNAPSHOT_SCHEMA, "meta": total,
                  "issues": rows, "labels": label_map}
    # The generation first: it is the one readers prefer, so a reader that
    # arrives during the three legacy writes still sees a coherent set.
    _write(base / SNAPSHOT_NAME, generation)
    _write(base / "issues.json", rows)
    _write(base / "labels.json", label_map)
    _write(base / "meta.json", total)


def read_snapshot(root: Path | None = None) -> dict | None:
    """The last successful listing as **one generation**, or ``None``.

    ``{issues, labels, meta}`` where ``meta`` is the same object ``meta.json``
    holds. A file from a different schema, or one that cannot be parsed, answers
    ``None`` so the caller falls back to the legacy triple — a half-understood
    generation is worse than an older but coherent one.
    """
    payload = _read((root or cache_root()) / SNAPSHOT_NAME)
    if not isinstance(payload, dict):
        return None
    if payload.get("schema_version") != SNAPSHOT_SCHEMA:
        return None
    issues = payload.get("issues")
    labels = payload.get("labels")
    meta = payload.get("meta")
    if not isinstance(issues, list) or not isinstance(labels, dict):
        return None
    if not isinstance(meta, dict):
        return None
    return {"issues": issues, "labels": labels, "meta": meta}


def read_labels(root: Path | None = None) -> dict:
    """``{number: labels}`` from the last issues read; ``{}`` when absent.

    Reads the same generation as :func:`read_issues` (P7-3), so a caller asking
    both questions cannot see one round's numbers beside another round's labels.
    """
    base = root or cache_root()
    snapshot = read_snapshot(base)
    if snapshot is not None:
        payload = snapshot["labels"]
    else:
        payload = _read(base / "labels.json")
    if not isinstance(payload, dict):
        return {}
    out = {}
    for key, value in payload.items():
        try:
            out[int(key)] = list(value or [])
        except (TypeError, ValueError):
            continue
    return out


def read_comments(issue: int, ttl_s: float, *,
                  root: Path | None = None, now: float | None = None) -> list | None:
    """The full comment listing while it is younger than ``ttl_s``."""
    path = (root or cache_root()) / "comments" / f"{int(issue)}.json"
    payload = _read(path)
    if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
        return None
    age = (time.time() if now is None else now) - float(payload.get("saved_at", 0))
    if age < 0 or age > float(ttl_s):
        return None
    return payload["rows"]


def write_comments(issue: int, rows: list, *,
                   root: Path | None = None) -> None:
    """Store one issue's full comment listing after a successful read."""
    base = root or cache_root()
    _write(base / "comments" / f"{int(issue)}.json",
           {"saved_at": time.time(), "rows": list(rows)})
