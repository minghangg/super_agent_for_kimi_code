"""``migration_preview``: what importing a package into a root would do (§6, 2b-1).

Why this module exists
---------------------
Migration is the one operation in #81 that **rewrites the target root**, so its
first half must be a question rather than an action. §6's flow begins with
``backup_verify`` and ends with a confirmed plan; this module is everything
between those two points, and it touches the filesystem only to *read*.

Three inputs and one answer:

* the **package** — a directory written by ``backup_create``, verified here so a
  plan is never built on bytes that changed (§6 hard criterion 2, and the reason
  the check runs in preview rather than "we will find out during import": an
  operator who sees "tampered" before confirming has not yet touched the target);
* the **target root** — where the payload would land;
* the **remaps** — ``OLD=NEW`` for values that name a place outside the source
  root, because the tool cannot invent a mapping and dropping the value silently
  would unwire the deployment.

What the answer contains, and why each part is there
----------------------------------------------------
``conflicts`` — files that exist in the target with **different bytes**. §6: "目标
非空且存在冲突时，不得默认覆盖". Identical files are listed separately in
``identical``: they are not a conflict (importing them again is a no-op), and
lumping the two together would make every re-run of a migration look dangerous.

``config_changes`` — the value-level rewrite from
:mod:`workbench_migration_paths`. Nothing here is written; the rewritten document
is handed back inside ``plan`` so ``apply`` can write **exactly** what was
previewed rather than recomputing it and hoping it agrees.

``warnings``/``unresolved`` — a path the operator must decide about, and the
relative values that keep resolving against the checkout. The former blocks apply,
the latter does not: ``new_workbench/x`` is a legitimate deployment shape, and
refusing it would block every pre-#81 workbench from moving at all.

``plan`` — one string, the digest of everything that decides the outcome. Two
previews that would do the same thing produce the same token, and a plan quoted
in a comment cannot be silently re-read as a different one.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import workbench_backup_verify, workbench_migration_paths
from . import workbench_migration_conflicts as conflicts_mod
from .workbench_backup_create import MANIFEST_NAME, PAYLOAD_DIR
from .workbench_backup_plan import CONFIG_TOP, is_excluded
from .workbench_result import result

#: Keys a plan carries so ``apply`` can be handed it back unchanged.
PLAN_KEYS = ("package", "target", "config_rel", "config_changes", "backup",
             "conflicts", "remaps", "schema")

#: The private document, from inside a root. Same spelling as
#: :data:`super_agent.workbench_root.CONFIG_REL`, written out because importing
#: the root module here would pull the env-variable rule into a pure planner.
CONFIG_REL = "config/agent.json"


def preview(package, target, *, remaps=None) -> dict:
    """Read both sides and answer what an import would change. Writes nothing.

    ``target`` is required: a migration with no destination is not a preview of
    anything, and defaulting to ``$SAFKC_WORKBENCH`` would make an accidental
    command rewrite the live deployment — the one root this milestone must never
    touch on its own.
    """
    if not str(package or "").strip():
        return result("migration_preview", ok=False, code="package_required",
                      errors=["migration_preview 需要一个包目录：--package <path>"])
    if not str(target or "").strip():
        return result("migration_preview", ok=False, code="target_required",
                      errors=["migration_preview 需要目标根：--target <path>"])
    pkg = Path(str(package)).resolve()
    dest = Path(str(target)).resolve()
    checked = workbench_backup_verify.verify(pkg)
    if not checked["ok"]:
        # §6 hard criterion 2, and it is answered *before* the target is read:
        # a plan built from a tampered package must not even look like a plan.
        return result("migration_preview", ok=False, code="package_invalid",
                      evidence={"package": str(pkg), "verify": checked["evidence"],
                                "verify_errors": checked["errors"]},
                      errors=[f"包未通过校验（{checked['code']}）："] + checked["errors"])
    manifest = _manifest(pkg)
    source_root = _source_root(manifest)
    evidence = {"package": str(pkg), "target": str(dest),
                "source_root": str(source_root or ""),
                "operation_id": manifest.get("operation_id"),
                "counts": manifest.get("counts") or {}}

    payload = pkg / PAYLOAD_DIR
    unresolved_entries = conflicts_mod.escaping(manifest)
    rewritten = _rewrite(pkg, dest, source_root, remaps)
    rendered = _changed_bytes(payload, rewritten)
    conflicts, identical = conflicts_mod.compare(payload, dest, manifest, rendered)
    warnings = list(rewritten["warnings"]) + _source_warnings(source_root, dest)
    errors: list[str] = list(rewritten["errors"])
    if conflicts:
        errors.append(f"目标根有 {len(conflicts)} 个同名不同内容的文件：不覆盖"
                      "（逐个列在 evidence.conflicts）")
    if unresolved_entries:
        errors.append(f"清单有 {len(unresolved_entries)} 个越界路径：拒绝导入")
    if rewritten["unresolved"]:
        errors.append(f"{len(rewritten['unresolved'])} 个绝对路径不在源根下，"
                      "也没有 --remap 说明（见 evidence.unresolved）")
    documents = rewritten["documents"]
    plan = {"package": str(pkg), "target": str(dest), "config_rel": CONFIG_REL,
            "config_changes": sorted(f"{c['file']}:{c['key']}"
                                     for c in rewritten["changes"]),
            "remaps": dict(remaps or {}),
            "conflicts": [row["path"] for row in conflicts],
            "backup": str(_backup_dir(dest, source_root)),
            "schema": _schema(documents)}
    # The digest travels **inside** the plan and beside it in ``evidence``: the
    # plan is what ``apply`` is handed, and an equality check there needs the
    # value it was built for, not a field it would have to look up by name.
    plan["digest"] = _digest(plan, documents=documents)
    evidence.update({
        "files": len(manifest.get("files") or []),
        "directories": len(manifest.get("directories") or []),
        "identical": identical,
        "conflicts": conflicts,
        "path_escape": unresolved_entries,
        "config_changes": rewritten["changes"],
        "rewritten_files": sorted(documents),
        "unresolved": rewritten["unresolved"],
        "plan": plan["digest"],
        "rewritten_bytes": {rel: len(json.dumps(doc, ensure_ascii=False))
                            for rel, doc in sorted(documents.items())},
    })
    ok = not errors
    out = result("migration_preview", ok=ok,
                 code="ok" if ok else ("conflict" if conflicts else "blocked"),
                 evidence=evidence, errors=errors, warnings=warnings)
    if not ok:
        # No plan on a refusal: the result shape has seven keys, and a caller that
        # merged ``apply`` into a refused preview would migrate from a plan whose
        # conflicts were never resolved.
        return out
    # Deliberately **not** in ``evidence``: a caller that copies the whole result
    # into a page or a comment would print the private document. ``apply`` takes
    # it from here, in-process only.
    out["plan"] = plan
    # Only the documents whose values changed: a file that needed no rewrite is
    # copied from the package byte-for-byte, and handing it to ``apply`` as
    # "revised" would re-serialise it and change bytes nobody asked to change.
    out["plan"]["revised"] = sorted(rendered)
    out["plan"]["documents"] = {rel: documents[rel] for rel in sorted(rendered)}
    return out

def _backup_dir(dest: Path, source_root) -> Path:
    """Where the pre-import backup goes: **outside** the target root.

    Deliberately not ``dest/backups``: a rollback must restore the target to its
    pre-migration state, and a snapshot left inside it is a new directory that was
    not there before — "restored" would then be an approximation. Beside the root
    (``<root>.backups``) it also survives the root being deleted, which is when a
    backup is worth most, and the name is derived rather than dated so two runs
    agree about it.
    """
    parent = dest.parent if dest.name else dest
    return parent / f"{dest.name or 'workbench'}.backups"


def _manifest(pkg: Path) -> dict:
    """The manifest ``verify`` already accepted, re-read for the pieces it drops."""
    return json.loads((pkg / MANIFEST_NAME).read_text(encoding="utf-8"))


def _source_root(manifest: dict):
    """The root recorded in the package, as a path; ``None`` when unusable."""
    raw = str(((manifest.get("workbench") or {}).get("root")) or "").strip()
    return Path(raw) if raw else None


def _render(doc) -> bytes:
    """The exact bytes ``apply`` writes for a rewritten document.

    One definition, used by both halves: preview hashes what apply will write, and
    a second serialisation (a different indent, say) would make every re-run
    disagree with itself.
    """
    return (json.dumps(doc, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _changed_bytes(payload: Path, rewritten: dict) -> dict:
    """``rel -> bytes`` for the documents whose values **actually changed**.

    Only the ones with a change: re-serialising a document that needed no rewrite
    still alters its bytes (the writer's line endings, its key order), and treating
    that as "the new content" would make every ordinary file look different from
    the target it was copied from — measured, a re-run against a migrated root
    reported a conflict on ``engine.json`` whose values never moved.

    A changed document is written in this module's canonical form, which is what
    ``_reconcile`` and the next preview both compare against: the same file, the
    same bytes, in every direction.
    """
    touched = {row["file"] for row in rewritten.get("changes") or []}
    return {rel: _render(doc) for rel, doc in (rewritten.get("documents") or {}).items()
            if rel in touched}


def _sha(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _rewrite(pkg: Path, dest: Path, source_root, remaps) -> dict:
    """Rewrite every packaged deployment file; return revised docs and the audit.

    Scope is :func:`candidates` — ``CONFIG_TOP`` minus the writer's exclusions —
    and not only the private document: the allowlist carries ``cwd`` per project,
    and §6 hard criterion 3 is "no old absolute path anywhere under the new root".
    Rewriting one file would satisfy a grep of the private document and fail the
    criterion on the next file that happens to hold a path.

    A file that does not parse is reported, not skipped: importing it unchanged
    would put a value the tool never saw into the new root, and the operator would
    learn about it from a failure far from here.
    """
    revised: dict[str, dict] = {}
    changes: list[dict] = []
    unresolved: list[dict] = []
    warnings: list[str] = []
    errors: list[str] = []
    payload = pkg / PAYLOAD_DIR
    for rel in candidates(_manifest(pkg)):
        path = payload / rel
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            errors.append(f"{rel} 读不出：{type(exc).__name__}: {exc}")
            continue
        if not isinstance(doc, dict):
            errors.append(f"{rel} 顶层不是 JSON 对象")
            continue
        out = workbench_migration_paths.rewrite_document(
            doc, source_root=source_root or "", target_root=dest, remaps=remaps)
        revised[rel] = out["doc"]
        changes.extend(dict(row, file=rel) for row in out["changes"])
        unresolved.extend(dict(row, file=rel) for row in out["unresolved"])
        warnings.extend(f"{rel}: {line}" for line in out["warnings"])
    if not revised:
        warnings.append("包里没有可解析的部署配置：没有可改写的值")
    return {"documents": revised, "changes": changes, "unresolved": unresolved,
            "warnings": warnings, "errors": errors}


def _source_warnings(source_root, dest: Path) -> list[str]:
    """The two facts an operator should know before confirming."""
    out: list[str] = []
    if source_root is None:
        out.append("包的 manifest 没有记录源根：绝对路径只能靠 --remap 处理")
    elif dest == source_root:
        out.append(f"目标根与源根相同（{dest}）：这是原地重写，不是迁移")
    return out


def _schema(documents) -> dict:
    """The schema_version the package declares, read from the rewritten document."""
    doc = (documents or {}).get(CONFIG_REL) or {}
    return {"schema_version": doc.get("schema_version") if doc else None,
            "configured": bool(doc)}


def _digest(plan: dict, *, documents) -> str:
    """Stable token over everything that decides this plan's outcome."""
    body = dict(plan)
    body.pop("backup", None)
    raw = json.dumps({"plan": body, "docs": documents}, sort_keys=True,
                     ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()[:16]


def candidates(manifest: dict) -> list[str]:
    """The packaged files a migration may rewrite, in sorted order.

    ``CONFIG_TOP`` is the one table that answers "which files describe this
    deployment" (2a wrote it), so the plan does not carry a second one. Excluded
    names are filtered again here because ``verify`` accepts any member the
    manifest lists; ``is_excluded`` is the writer's own rule.
    """
    tops = {name.rstrip("/") for name in CONFIG_TOP}
    out: list[str] = []
    for row in manifest.get("files") or []:
        rel = conflicts_mod.normalize(row.get("path"))
        if not rel or rel.split("/", 1)[0] not in tops:
            continue
        if is_excluded(rel):
            continue
        out.append(rel)
    return sorted(out)


__all__ = ["CONFIG_REL", "PLAN_KEYS", "candidates", "preview"]
