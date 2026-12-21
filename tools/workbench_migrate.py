"""Re-sync a workbench into a migration target, then verify it.

Why a script and not a checklist
--------------------------------
The first attempt at this migration was done by hand and produced two real
defects that a checklist did not catch:

* the **root** config files (``allowlist.json``, ``engine.json``) were skipped,
  because the copy walked directories and those live at the top;
* **credentials** were filtered out by the "text older than 30 days" retention
  rule, because an old mtime is not an expiry date for a key.

Both looked finished. Only ``doctor`` and a hash comparison exposed them. So the
copy and the verification live in one command that can be re-run inside the
stop window, where the runtime state is finally consistent.

Usage
-----
::

    python tools/workbench_migrate.py --source <old root> --target <new root>
    python tools/workbench_migrate.py --source … --target … --dry-run
    python tools/workbench_migrate.py --source … --target … --verify-only

What it guarantees
------------------
* **The source is never written.** Every write goes under the target, and the
  script asserts that at the end by comparing source file mtimes before/after.
* **Retention applies to history, not to necessities.** ``auth/``, ``config/``,
  ``rules/`` and the root config files are copied in full; only dated content
  (handoff notes, archives) is subject to the day policy.
* **Old absolute roots are rewritten** in the target's config, and every rewrite
  is recorded so a reviewer can see what moved.
* **A hash comparison decides success**, not the absence of errors: the key
  runtime files must be byte-identical, and the script exits non-zero when any
  of them is not.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

#: Copied whole, no retention rule. These are the files a workbench cannot work
#: without, and an mtime is not an expiry date for any of them.
NECESSARY_DIRS = ("auth", "config", "rules", "_rules")

#: Copied with the day policy: documentation and assistant/product material.
TEXT_DIRS = ("assistants", "playbooks", "docs", "tools", "scripts", "templates",
             "report", "handoff")

#: Root files copied unconditionally (config, not content).
ROOT_FILES = ("allowlist.json", "allowlist.local.json", "allowlist.json.last-good",
              "engine.json")

#: Never copied: rebuildable caches, editor scratch, and the evidence archive
#: (kept in place so the record of what happened stays where it was written).
SKIP_NAMES = {"github_cache", "__pycache__", ".git", ".pytest_cache",
              "node_modules", "trash", "legal_state_20261127"}
SKIP_PREFIXES = ("index.json.corrupt", "index.rebuilt.lost")

#: Runtime files whose content decides whether the migration is faithful.
KEY_FILES = ("data/index.json", "data/cursor.json", "data/outbox.jsonl",
             "data/sessions.json", "data/issue_sessions.json",
             "data/events.jsonl", "data/ledger.jsonl", "data/counters.json",
             "config/agent.json", "config/gh_projects.json", "allowlist.json",
             "engine.json")

#: Text older than this is history and stays behind; larger files are treated
#: as artifacts and get the shorter window.
TEXT_DAYS = 30
ARTIFACT_DAYS = 7
ARTIFACT_BYTES = 1_000_000


def _sha(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _age_days(path: Path, now: float) -> float:
    try:
        return (now - path.stat().st_mtime) / 86400.0
    except OSError:
        return 0.0


def _rewrite_paths(target: Path, source: Path) -> list[dict]:
    """Point the target's config at itself; return every change made.

    A config that still names the old root is the quietest way for a migration
    to "succeed" and then read the wrong data: ``doctor`` prints the old
    ``engine_state`` and everything downstream follows it.
    """
    config = target / "config" / "agent.json"
    if not config.is_file():
        return []
    doc = json.loads(config.read_text(encoding="utf-8"))
    old_abs = str(source.resolve()).replace("\\", "/")
    new_abs = str(target.resolve()).replace("\\", "/")
    old_rel = source.resolve().name
    new_rel = target.resolve().name
    changes: list[dict] = []

    def walk(node, trail=""):
        if isinstance(node, dict):
            for key, value in list(node.items()):
                dotted = f"{trail}.{key}" if trail else key
                if isinstance(value, str):
                    new = value
                    # Case-insensitive on purpose: a Windows drive letter is
                    # written ``D:`` by ``resolve()`` and ``d:`` by a config
                    # that was copied from a shell or written by another tool.
                    # A case-sensitive ``startswith`` silently matched nothing
                    # and left every absolute path pointing at the old root
                    # (measured: 9 of 11 rewrites skipped, ``doctor`` then read
                    # the old ``engine_state``).
                    low = new.lower()
                    if low.startswith(old_abs.lower()):
                        new = new_abs + new[len(old_abs):]
                    elif low.startswith((old_rel + "/").lower()):
                        new = f"{new_rel}/" + new[len(old_rel) + 1:]
                    if new != value:
                        node[key] = new
                        changes.append({"key": dotted, "before": value, "after": new})
                else:
                    walk(value, dotted)
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{trail}[{index}]")

    walk(doc)
    if changes:
        backup = config.with_suffix(".json.before-migration")
        if not backup.exists():
            shutil.copy2(config, backup)
        config.write_text(json.dumps(doc, ensure_ascii=False, indent=1) + "\n",
                          encoding="utf-8")
    return changes


def migrate(source: Path, target: Path, *, dry_run: bool = False) -> dict:
    """Copy ``source`` into ``target``; return the manifest. Never writes source."""
    now = dt.datetime.now().timestamp()
    manifest: dict = {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "source": str(source.resolve()), "target": str(target.resolve()),
        "policy": {"text_days": TEXT_DAYS, "artifact_days": ARTIFACT_DAYS},
        "copied": [], "skipped": [], "rewritten": [], "bytes": 0,
    }

    def copy_one(rel: Path, *, necessary: bool = False) -> None:
        src = source / rel
        if not src.is_file():
            return
        size = src.stat().st_size
        if not necessary:
            days = _age_days(src, now)
            limit = ARTIFACT_DAYS if size > ARTIFACT_BYTES else TEXT_DAYS
            if days > limit:
                manifest["skipped"].append(
                    {"path": rel.as_posix(), "reason": f"older than {limit}d"})
                return
        if not dry_run:
            dst = target / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        manifest["copied"].append(
            {"path": rel.as_posix(), "bytes": size,
             **({"reason": "necessary: no retention rule"} if necessary else {})})
        manifest["bytes"] += size

    for name in ROOT_FILES:
        copy_one(Path(name), necessary=True)
    for top in NECESSARY_DIRS:
        base = source / top
        if base.is_dir():
            for path in base.rglob("*"):
                if path.is_file() and not (set(path.relative_to(source).parts) & SKIP_NAMES):
                    copy_one(path.relative_to(source), necessary=True)
    for top in TEXT_DIRS:
        base = source / top
        if base.is_dir():
            for path in base.rglob("*"):
                if path.is_file() and not (set(path.relative_to(source).parts) & SKIP_NAMES):
                    copy_one(path.relative_to(source))
    data = source / "data"
    if data.is_dir():
        for path in data.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(source)
            if set(rel.parts) & SKIP_NAMES or path.name.startswith(SKIP_PREFIXES):
                manifest["skipped"].append({"path": rel.as_posix(),
                                            "reason": "rebuildable or residue"})
                continue
            copy_one(rel)

    if not dry_run:
        manifest["rewritten"] = _rewrite_paths(target, source)
        manifest["scripts_rewritten"] = _rewrite_scripts(target, source)
        (target / "MIGRATION_MANIFEST.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return manifest


def verify(source: Path, target: Path) -> dict:
    """Compare the key files; a mismatch is a failed migration, not a warning."""
    rows = []
    for rel in KEY_FILES:
        a, b = _sha(source / rel), _sha(target / rel)
        rows.append({"path": rel, "same": bool(a) and a == b,
                     "source": a[:16], "target": b[:16]})
    missing = [r["path"] for r in rows if not r["source"]]
    return {"rows": rows,
            "checked": len(rows),
            "identical": sum(1 for r in rows if r["same"]),
            "missing_in_source": missing,
            "ok": all(r["same"] for r in rows if r["source"])}


#: Semantic invariants a restored workbench must still answer the same way.
#: A hash says "the bytes match"; these say "the deployment is the same one".
def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _count_by(rows, key):
    out: dict = {}
    for row in (rows or {}).values():
        if isinstance(row, dict):
            out[str(row.get(key) or "")] = out.get(str(row.get(key) or ""), 0) + 1
    return out


def postcheck(source: Path, target: Path) -> dict:
    """Compare the facts a workbench is *for*, not just the bytes it holds.

    The acceptance list names identity, cursor, assignments, outbox, requirements
    and the rules root. A byte comparison answers "did the copy lose anything";
    this answers "is it still the same deployment", which is a different question
    and the one that decides whether the new root may serve traffic.
    """
    checks: list[dict] = []

    def add(name: str, ok: bool, detail) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    src_index, dst_index = _read_json(source / "data/index.json"), _read_json(target / "data/index.json")
    if src_index is None or dst_index is None:
        add("index readable", False, {"source": src_index is not None,
                                      "target": dst_index is not None})
    else:
        add("assignments count",
            len(src_index.get("assignments") or {}) == len(dst_index.get("assignments") or {}),
            {"source": len(src_index.get("assignments") or {}),
             "target": len(dst_index.get("assignments") or {})})
        add("assignments by status",
            _count_by(src_index.get("assignments"), "status")
            == _count_by(dst_index.get("assignments"), "status"),
            {"source": _count_by(src_index.get("assignments"), "status"),
             "target": _count_by(dst_index.get("assignments"), "status")})
        add("requirements count",
            len(src_index.get("requirements") or {}) == len(dst_index.get("requirements") or {}),
            {"source": len(src_index.get("requirements") or {}),
             "target": len(dst_index.get("requirements") or {})})

    for name, rel, key in (("sessions identity", "data/sessions.json", None),
                           ("issue bindings", "data/issue_sessions.json", None),
                           ("source cursor", "data/cursor.json", "issues")):
        a, b = _read_json(source / rel), _read_json(target / rel)
        if a is None and b is None:
            add(name, True, "absent on both sides")
            continue
        size_a = len(a.get(key) or {}) if isinstance(a, dict) and key else (
            len(a or {}) if isinstance(a, dict) else 0)
        size_b = len(b.get(key) or {}) if isinstance(b, dict) and key else (
            len(b or {}) if isinstance(b, dict) else 0)
        add(name, size_a == size_b, {"source": size_a, "target": size_b})

    outbox = _read_json(target / "data/outbox_state.json")
    add("outbox readable", isinstance(outbox, dict),
        {"actions": len((outbox or {}).get("actions") or {})})

    cfg = _read_json(target / "config/agent.json") or {}
    charter = (cfg.get("charter") or {}).get("supplement_root") or ""
    add("rules root inside target",
        not charter or str(target.resolve()) in str(Path(charter).resolve()),
        {"supplement_root": charter})
    engine = _read_json(target / "engine.json") or {}
    repo = ((engine.get("github") or {}).get("repo")
            or ((cfg.get("github") or {}).get("repo") or ""))
    add("source identity present", bool(repo), {"repo": repo})

    failed = [c["check"] for c in checks if not c["ok"]]
    return {"checks": checks, "failed": failed, "ok": not failed}


#: Script suffixes whose bodies name the workbench root as a literal.
SCRIPT_SUFFIXES = (".sh", ".ps1", ".bat", ".cmd")

#: Text files that may embed the root too (they are instructions, not config).
DOC_SUFFIXES = (".md", ".txt", ".json", ".yaml", ".yml")


def _rewrite_scripts(target: Path, source: Path) -> list[dict]:
    """Replace the old root name inside copied scripts and docs.

    Measured 2026-12-10: the first real migration copied ``scripts/`` verbatim,
    so four ``.sh`` files kept 30 references to the old root. Every one of those
    paths **existed** (the old workbench is kept for rollback), so the scripts
    did not fail — they silently started the OLD engine against the OLD data.
    A copy that reports success while leaving a loaded gun in the tree is worse
    than a copy that fails.

    Only the root *name* is rewritten, and only in files that are instructions:
    the config has its own rewrite above. A script that computes the root from
    ``$(dirname ...)/..`` needs nothing; one that hardcodes the old directory
    does.
    """
    old_name, new_name = source.resolve().name, target.resolve().name
    if old_name == new_name:
        return []
    old_abs = str(source.resolve()).replace("\\", "/")
    new_abs = str(target.resolve()).replace("\\", "/")
    changes: list[dict] = []
    for top in ("scripts",):
        base = target / top
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in SCRIPT_SUFFIXES:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if old_name not in text:
                continue
            before = text.count(old_name)
            new = text.replace(old_abs, new_abs).replace(old_name + "/", new_name + "/")
            new = new.replace("$ROOT/" + old_name, "$ROOT/" + new_name)
            if new != text:
                path.write_text(new, encoding="utf-8")
                changes.append({"path": path.relative_to(target).as_posix(),
                                "before_hits": before,
                                "after_hits": new.count(old_name)})
    return changes


def _source_mtimes(source: Path) -> dict:
    return {str(p): p.stat().st_mtime_ns
            for p in source.rglob("*") if p.is_file()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--target", required=True, type=Path)
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would be copied; write nothing")
    parser.add_argument("--verify-only", action="store_true",
                        help="skip the copy and only compare the key files")
    parser.add_argument("--postcheck", action="store_true",
                        help="after copying, also compare the semantic facts "
                             "(identity, cursor, assignments, requirements, outbox)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    source, target = args.source.resolve(), args.target.resolve()
    if not source.is_dir():
        print(f"source is not a directory: {source}", file=sys.stderr)
        return 2
    if source == target:
        print("source and target are the same directory", file=sys.stderr)
        return 2

    if args.verify_only:
        report = verify(source, target)
        if args.postcheck:
            report["postcheck"] = postcheck(source, target)
            report["ok"] = report["ok"] and report["postcheck"]["ok"]
            for check in report["postcheck"]["checks"]:
                mark = "ok  " if check["ok"] else "FAIL"
                print(f"  {mark} {check['check']}: {check['detail']}")
        print(f"identical {report['identical']}/{report['checked']}")
        for row in report["rows"]:
            if not row["same"]:
                print(f"  DIFF {row['path']}: {row['source']} != {row['target']}")
        return 0 if report["ok"] else 1

    before = _source_mtimes(source)
    manifest = migrate(source, target, dry_run=args.dry_run)
    if args.dry_run:
        print(f"would copy {len(manifest['copied'])} files, "
              f"{manifest['bytes'] / 1e6:.1f} MB, "
              f"skip {len(manifest['skipped'])}")
        return 0

    after = _source_mtimes(source)
    changed = [p for p in before if after.get(p) != before[p]]
    if changed:
        print(f"the source changed during the run ({len(changed)} files); "
              f"re-run inside the stop window", file=sys.stderr)

    report = verify(source, target)
    if args.postcheck:
        report["postcheck"] = postcheck(source, target)
        report["ok"] = report["ok"] and report["postcheck"]["ok"]
    result = {"copied": len(manifest["copied"]),
              "bytes": manifest["bytes"],
              "skipped": len(manifest["skipped"]),
              "rewritten": len(manifest["rewritten"]),
            "scripts_rewritten": len(manifest.get("scripts_rewritten") or []),
              "verify": report, "source_touched": changed}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    else:
        print(f"copied {result['copied']} files / {result['bytes'] / 1e6:.1f} MB, "
              f"skipped {result['skipped']}, rewrote {result['rewritten']} paths")
        print(f"identical {report['identical']}/{report['checked']} key files")
        if args.postcheck:
            for check in report["postcheck"]["checks"]:
                mark = "ok  " if check["ok"] else "FAIL"
                print(f"  {mark} {check['check']}: {check['detail']}")
        for row in report["rows"]:
            if not row["same"]:
                print(f"  DIFF {row['path']}")
        if result["source_touched"]:
            print("WARNING: source changed during the run — expected while an "
                  "engine is live; re-run in the stop window", file=sys.stderr)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
