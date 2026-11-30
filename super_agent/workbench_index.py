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
from pathlib import Path

from . import workbench_ui_config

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


__all__ = ["INDEX_NAME", "document", "path", "records", "table"]
