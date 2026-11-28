"""``backup_verify``: the package is exactly what its manifest says (#81 2a).

Why this module exists
----------------------
A backup nobody checked is a directory with a hopeful name. The verifier is the
half of 2a that makes a restore safe, and it is deliberately suspicious in four
different directions (§10-5, 裁决 7246570564 硬判据 2/5):

* **a file whose bytes changed** — the hash in the manifest no longer matches;
* **a file that is present but unlisted** — nothing vouches for it, and the
  restore would carry whatever it is;
* **a file that is listed but missing** — the package is incomplete, which is
  indistinguishable from "tampered" at restore time and must be reported now;
* **a schema this checkout cannot read** — a package from other rules would be
  restored into a workbench whose loader refuses it.

Every finding names the offending path. A verifier that says "corrupt" without
naming the file sends the operator to a full comparison by hand, which is the
practical equivalent of having no verifier.

Nothing here reads the source workbench: a package must be verifiable on the
machine that will restore it, where the original may not exist at all. That is
also why the checks compare against ``manifest.json`` alone — the package is
self-describing by construction.
"""
from __future__ import annotations

import json
from pathlib import Path

from .workbench_backup_create import (
    FORMAT_VERSION,
    MANIFEST_NAME,
    PAYLOAD_DIR,
    sha256_file,
)
from .workbench_backup_paths import escape_reason, normalize
from .workbench_backup_plan import scan_file
from .workbench_result import result

#: Keys a manifest must carry to be interpretable. A package missing one was not
#: written by this code (or was truncated), and guessing the default is how a
#: verification passes a package nothing can restore from.
REQUIRED_KEYS = ("format_version", "operation_id", "created_at", "workbench",
                 "mode", "counts", "files")


def verify(path) -> dict:
    """Check one package directory; return the one result shape.

    ``ok=False`` means "do not restore from this"; every reason is in ``errors``
    and is phrased with the relative path, so a script can act on it and a person
    can look at the file.
    """
    pkg = Path(path)
    if not pkg.is_dir():
        return result("backup_verify", ok=False, code="package_missing",
                      errors=[f"备份包不存在或不是目录：{pkg}"])
    manifest_path = pkg / MANIFEST_NAME
    if not manifest_path.is_file():
        return result("backup_verify", ok=False, code="manifest_missing",
                      errors=[f"{manifest_path} 不存在：没有清单就不是备份包"])
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return result("backup_verify", ok=False, code="manifest_unreadable",
                      errors=[f"{manifest_path} 读不出：{type(exc).__name__}: {exc}"])
    if not isinstance(manifest, dict):
        return result("backup_verify", ok=False, code="manifest_invalid",
                      errors=[(f"{manifest_path} 顶层应是 JSON 对象，"
                               f"实际是 {type(manifest).__name__}")])
    missing = [key for key in REQUIRED_KEYS if key not in manifest]
    if missing:
        return result("backup_verify", ok=False, code="manifest_incomplete",
                      errors=[f"{MANIFEST_NAME} 缺字段：{', '.join(missing)}"])
    if manifest.get("format_version") != FORMAT_VERSION:
        return result("backup_verify", ok=False, code="format_unsupported",
                      evidence={"format_version": manifest.get("format_version")},
                      errors=[(f"format_version={manifest.get('format_version')!r}，"
                               f"本机只认 {FORMAT_VERSION}")])

    listed = _listed(manifest)
    if listed is None:
        return result("backup_verify", ok=False, code="manifest_invalid",
                      errors=[f"{MANIFEST_NAME} 的 files 应是对象列表"])
    evidence = {"package": str(pkg), "operation_id": manifest.get("operation_id"),
                "mode": manifest.get("mode"),
                "schema_version": (manifest.get("workbench") or {}).get("schema_version"),
                "counts": _counts(manifest), "checked": 0}
    errors: list[str] = []
    warnings: list[str] = []

    rels = [str(row.get("path") or "") for row in manifest["files"]]
    for rel in sorted({rel for rel in rels if rels.count(rel) > 1}):
        errors.append(f"{rel}：清单里重复登记")

    payload = pkg / PAYLOAD_DIR
    for rel, entry in sorted(listed.items()):
        reason = escape_reason(rel)
        if reason:
            # A manifest entry is not a member because it is listed; it is a
            # member because it lives inside ``files/``. Verified against the
            # *entry* so ``files/../../x`` is refused before any path is joined
            # (QA 7246921728 P0: it used to pass, checked+1, errors=[]).
            errors.append(f"{rel}：清单路径{reason}，拒绝")
            continue
        target = payload / rel
        if not target.is_file():
            errors.append(f"{rel}：清单登记了但包里没有")
            continue
        want = str(entry.get("sha256") or "")
        got = sha256_file(target)
        if want != got:
            errors.append(f"{rel}：hash 不符（清单 {want[:19]}…，实际 {got[:19]}…）")
            continue
        size = entry.get("bytes")
        if isinstance(size, int) and target.stat().st_size != size:
            errors.append(f"{rel}：字节数不符（清单 {size}，实际 {target.stat().st_size}）")
            continue
        rule = scan_file(target)
        if rule:
            errors.append(f"{rel}：含凭据形状（{rule}），不能作为可恢复包")
            continue
        evidence["checked"] += 1

    if manifest.get("contains_credentials"):
        errors.append("manifest 自称含凭据（contains_credentials=true）："
                      "这样的包不应被产出，也不应被恢复")

    errors.extend(_directory_errors(payload, manifest))
    unlisted = _unlisted(payload, set(listed))
    errors.extend(f"{rel}：包里有但清单未登记" for rel in unlisted)

    code = "ok" if not errors else "verify_failed"
    if len(errors) == 1:
        if "未登记" in errors[0]:
            code = "unlisted_file"
        elif "清单路径" in errors[0]:
            code = "path_escape"
    return result("backup_verify", ok=not errors, code=code, evidence=evidence,
                  errors=errors, warnings=warnings)


def _directory_errors(payload: Path, manifest: dict) -> list[str]:
    """Problems with the manifest's ``directories`` list (QA P1-1).

    Two directions, the same as files: a declared directory that is absent from
    the package, and a traversal-shaped declaration. An *unlisted* directory is
    not an error here — a parent directory is created implicitly by the files
    inside it, and refusing that would fail every ordinary package.
    """
    errors: list[str] = []
    rows = manifest.get("directories")
    if not isinstance(rows, list):
        # Written before this field existed. Say so rather than passing: the
        # package is readable, but it cannot rebuild empty directories, and a
        # silent pass is what 2b would then act on.
        return ["manifest 没有 directories 段：这份包无法重建空目录（旧格式）"]
    for raw in rows:
        rel = str(raw or "")
        reason = escape_reason(rel)
        if reason:
            errors.append(f"{rel}：目录路径{reason}，拒绝")
            continue
        if not (payload / rel).is_dir():
            errors.append(f"{rel}：清单登记了目录但包里没有")
    return errors


def _listed(manifest: dict) -> dict | None:
    """``rel -> entry``, normalised to ``/``; ``None`` when unreadable.

    Traversal entries are **kept** here and rejected by the caller: dropping them
    would make the "manifest declares it, package has it" comparison blind to
    exactly the entries that matter, and an error that names the entry is the
    only kind an operator can act on.
    """
    rows = manifest.get("files")
    if not isinstance(rows, list):
        return None
    out: dict[str, dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            return None
        rel = normalize(row.get("path"))
        if not rel:
            return None
        out.setdefault(rel, row)
    return out


def _counts(manifest: dict) -> dict:
    counts = manifest.get("counts")
    return counts if isinstance(counts, dict) else {}


def _unlisted(payload: Path, listed: set[str]) -> list[str]:
    """Every file under ``files/`` the manifest does not name, sorted."""
    if not payload.is_dir():
        return []
    found = [path.relative_to(payload).as_posix()
             for path in payload.rglob("*") if path.is_file()]
    return sorted(rel for rel in found if rel not in listed)


__all__ = ["REQUIRED_KEYS", "verify"]