"""The engine's runtime ledger file, opened once per page request (#152).

Why this module exists
----------------------
``index.json`` is the engine's assignment ledger, and four readers now open it:
the project view (#148), the issue timeline, the backlog/stall list and the
global search (#152). They all start with the same three questions — where is
the file, did it open, is it a document at all — and all three must answer
"unreadable" differently from "empty". ``index.json`` missing is *not* "nothing
in flight", and a table missing from it is *not* "no records": rendering either
as ``0`` is the one failure #148 and #152 硬判据 4 both name.

**Only the file half lives here.** Which table a reader needs, and what a table
that is absent means for *that* question, stays with the reader: the project
view needs ``assignments``, the timeline needs ``routes``/``pm_frames``/…, and
a shared "give me every table" accessor would let a reader invent an empty one.

Nothing here writes, and no path leaves this module absolute: ``path`` is
root-relative, like every other path the page publishes.
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from . import issuekey, workbench_ui_config

#: The file name inside the runtime root.
INDEX_NAME = "index.json"


def path(root, doc: dict, cfg) -> Path | None:
    """The first existing ``index.json`` among the runtime roots, else ``None``.

    Same candidate order as the health snapshot
    (:func:`workbench_ui_config.runtime_dirs`): a deployment on another disk
    keeps its ledger there, and a page that only looked under ``data/`` would
    report a running engine's assignments as missing.
    """
    return workbench_ui_config.runtime_file(root, doc, cfg, INDEX_NAME)


def document(root, doc: dict, cfg) -> dict:
    """``{ok, code, path, problem, raw}``; never raises.

    ``code`` is ``""`` when ``ok``: ``index_missing`` / ``index_unreadable`` /
    ``index_shape`` name the three ways there is no usable document, and each
    one is a different sentence for the page.
    """
    found = path(root, doc, cfg)
    if found is None:
        return {"ok": False, "code": "index_missing", "path": "", "raw": {},
                "problem": f"找不到运行态 {INDEX_NAME}：查过声明目录与 data/、state/"}
    rel = workbench_ui_config.relative_to_root(found, root)
    try:
        raw = json.loads(found.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"ok": False, "code": "index_unreadable", "path": rel, "raw": {},
                "problem": f"{rel} 读不出：{type(exc).__name__}: {exc}"}
    if not isinstance(raw, dict):
        return {"ok": False, "code": "index_shape", "path": rel, "raw": {},
                "problem": f"{rel} 顶层不是对象"}
    return {"ok": True, "code": "", "path": rel, "problem": "", "raw": raw}


def table(raw: dict, name: str) -> tuple[dict | None, str]:
    """``(table, problem)`` for one key; ``None`` plus a reason when unusable.

    A missing key is not an empty table. The index is a file a person may edit
    and an older version may have written, so "the key is absent" means this
    page does not understand the document — and a reader that took it as empty
    would report a live engine as idle.
    """
    value = raw.get(name)
    if value is None:
        return None, f"{INDEX_NAME} 没有 {name} 表"
    if not isinstance(value, dict):
        return None, f"{INDEX_NAME} 的 {name} 不是对象"
    return value, ""


def records(table_: dict) -> list[dict]:
    """The dict values of a table, skipping anything that is not a record.

    ``index.json`` is written by several engine versions, so one malformed
    record must not cost the reader the other two hundred — the engine's own
    retry pass skips a bad route for exactly this reason.
    """
    return [rec for rec in table_.values() if isinstance(rec, dict)]


class Node(NamedTuple):
    """One dict anywhere in the document, with the thread it belongs to.

    ``table`` is the top-level key it was reached through; ``path`` is where it
    sits (``issues/<thread>/needs_person[3]``); ``own_thread`` is set only when
    *this* record names a thread (a ``thread`` field or a thread-shaped key),
    while ``thread`` is inherited from the nearest ancestor that did.

    The two are different questions and both callers need both: a
    ``needs_person`` entry carries a comment id but no thread of its own (a cid
    search must reach it), while an issue-number search must not report one row
    per nested entry of the issue it already matched.
    """

    table: str
    path: str
    key: str
    rec: dict
    thread: str
    own_thread: str


def thread_of(value) -> str:
    """``owner/repo#N`` from a key or field, normalised; ``""`` otherwise.

    A key of the engine's ``<thread>|<cid>`` shape (``needs_person_resolved``)
    is read by its left half. A bare number is **not** a thread: the legacy
    numeric keys in ``issues`` name no repository, and printing one as a thread
    would attribute the row to a project that may not be the one it came from.
    """
    head = str(value or "").split("|", 1)[0].strip()
    repo, number = issuekey.split_key(head)
    if not repo or number is None:
        return ""
    return issuekey.thread_key(repo, number)


def key_comment_id(value) -> int | None:
    """The cid in an engine key of the ``<thread>|<cid>`` shape, else ``None``."""
    text = str(value or "")
    if "|" not in text:
        return None
    tail = text.rsplit("|", 1)[1].strip()
    return int(tail) if tail.isdigit() else None


def walk(raw: dict) -> Iterator[Node]:
    """Every dict in the document, depth first, in a stable order.

    Recursive on purpose. ``index.json`` keeps comment ids in three shapes: a
    record's own field, a list inside a record (``issues[…].needs_person[]``),
    and the key of a table (``needs_person_resolved``'s ``thread|cid``). A
    reader that looked only at top-level records missed 152 of 678 local cids —
    22%, including the scout comment #152 exists to cite — and then reported
    「没有匹配项」, which is 硬判据 4's failure wearing a different hat.
    """
    for name, value in sorted(raw.items()):
        if not isinstance(value, dict):
            continue
        for key, rec in sorted(value.items()):
            if not isinstance(rec, dict):
                continue
            yield from _walk_record(name, str(key), rec, f"{name}/{key}", "")


def _walk_record(name: str, key: str, rec: dict, path: str,
                 inherited: str) -> Iterator[Node]:
    own = thread_of(rec.get("thread")) or thread_of(key)
    thread = own or inherited
    yield Node(name, path, key, rec, thread, own)
    for field, value in sorted(rec.items()):
        if isinstance(value, dict):
            yield from _walk_record(name, key, value, f"{path}/{field}", thread)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, dict):
                    yield from _walk_record(name, key, item,
                                            f"{path}/{field}[{index}]", thread)


__all__ = ["INDEX_NAME", "document", "path", "records", "table"]
