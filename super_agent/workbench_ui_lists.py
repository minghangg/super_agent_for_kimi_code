"""The two lists the page shows: backup packages and archive batches (#81 M3).

Why this module exists
----------------------
``workbench_ui_view`` grew past the 300-line line carrying three subjects; this
is the one that reads *directories*. It is separate from
:mod:`super_agent.workbench_ui_config` because a listing and a configuration
answer different questions, and because hashing is expensive: the list must be
cheap enough to render on every request, while a verification is a deliberate
call from one row.

Two rules carried from the modules these facts come from:

* **the index is references only** (§7). ``archive/index.json`` names a batch;
  per-file rows live in the batch's own manifest, and this module never opens
  one to build a list.
* **verify resolves a name, not a path.** :func:`verify_package` looks the name
  up in the listing it just built, so a crafted name cannot become a path that
  the verifier then follows.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import workbench_archive_index, workbench_backup_create, workbench_backup_verify

#: Package directory prefix, from the writer that names them.
PKG_PREFIX = workbench_backup_create.PKG_PREFIX

#: Where packages live, **relative to the workbench root**. Published as text so
#: a page never carries a second absolute path beside the root.
BACKUPS_DIR = "backups"

#: How many rows the overview quotes; the full list has its own page.
LIST_LIMIT = 5

#: Manifest fields the page may publish. Anything else in a hand-written
#: manifest — per-file hash rows, say — is not what a person reads here.
MANIFEST_FIELDS = ("format_version", "operation_id", "created_at", "mode",
                   "counts", "contains_credentials", "workbench")


def rows(root) -> list[dict]:
    """Every package under ``<root>/backups``; manifest facts only, no hashing."""
    base = Path(root) / "backups"
    if not base.is_dir():
        return []
    out = []
    for path in sorted(base.iterdir()):
        if not path.is_dir() or not path.name.startswith(PKG_PREFIX):
            continue
        manifest, problem = manifest_of(path)
        counts = manifest.get("counts") or {}
        out.append({
            "name": path.name,
            "manifest_ok": not problem,
            "problem": problem,
            "created_at": str(manifest.get("created_at") or ""),
            "mode": str(manifest.get("mode") or ""),
            "files": counts.get("files"),
            "bytes": counts.get("bytes"),
            "contains_credentials": manifest.get("contains_credentials"),
            "operation_id": str(manifest.get("operation_id") or ""),
        })
    return out


def manifest_of(pkg) -> tuple[dict, str]:
    """``(whitelisted manifest, problem)``; ``({}, reason)`` when unreadable."""
    path = Path(pkg) / workbench_backup_create.MANIFEST_NAME
    if not path.is_file():
        return {}, "没有 manifest.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"manifest.json 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(raw, dict):
        return {}, "manifest.json 顶层不是对象"
    return {key: raw.get(key) for key in MANIFEST_FIELDS}, ""


def listing(insp: dict) -> dict:
    """The backups/archive page's data, or the refusal it inherited."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"), "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    root = Path(insp["evidence"]["root"])
    return {
        "ok": True,
        "warnings": list(insp.get("warnings") or []),
        "root": str(root),
        # Relative to the root, like every other path this page publishes: the
        # root itself is the deployment's identity, everything below it is not
        # (#81 M3 QA 7251113280 P2-1).
        "backups_dir": BACKUPS_DIR,
        "packages": rows(root),
        "archive": archive(root),
    }


def archive(root) -> dict:
    """``{ok, problem, batches}`` from ``archive/index.json`` (references only)."""
    doc, problem = workbench_archive_index.load(root)
    batches = [{key: raw.get(key) for key in workbench_archive_index.ENTRY_KEYS}
               for raw in (doc.get("batches") or []) if isinstance(raw, dict)]
    return {"ok": not problem, "problem": problem, "batches": batches}


def verify_package(insp: dict, name: str) -> dict:
    """Verify one package **by name from the listing**, never by a joined path."""
    data = listing(insp)
    if not data.get("ok"):
        return {"ok": False, "code": "root_missing",
                "errors": data.get("errors") or []}
    row = next((item for item in data["packages"] if item["name"] == name), None)
    if row is None:
        return {"ok": False, "code": "package_unknown",
                "errors": [f"没有这个备份包：{name}"]}
    result = workbench_backup_verify.verify(
        Path(data["root"]) / "backups" / row["name"])
    ev = result.get("evidence") or {}
    return {
        "ok": bool(result.get("ok")),
        "code": result.get("code"),
        "package": row["name"],
        "checked": ev.get("checked"),
        "mode": ev.get("mode"),
        "schema_version": ev.get("schema_version"),
        "errors": list(result.get("errors") or []),
        "warnings": list(result.get("warnings") or []),
    }


__all__ = ["BACKUPS_DIR", "LIST_LIMIT", "MANIFEST_FIELDS", "PKG_PREFIX", "archive",
           "listing",
           "manifest_of", "rows", "verify_package"]
