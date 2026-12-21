"""``deployment preview``: what importing a P2-1 package would write (P2-2).

P2-1 produces a package; P2-2 is the half that must **not** write yet. The order
is the requirement: the package is verified first, and a package that fails
verification never becomes a preview -- an operator told "tampered" before
confirming has not touched the target, and one told afterwards has.

The answer is a diff, not a plan to execute: which files would be identical
(skipped), which collide with different bytes (a conflict, never overwritten),
which values would be bound, and which the tool cannot bind. The 30/7-day
retention window the package applied is printed too, because "the history is
short" is a fact about the *source* machine that a reader of a preview needs.

Two rewrite rules, chosen by the document, never mixed: a **v3** document
(``schema_version >= 3``) has its path leaves bound to ``root://`` /
``project://<key>/{cwd,rules,runtime}`` / ``session://root`` by
:mod:`super_agent.deployment_bindings`; a **legacy** document is handed to
:func:`super_agent.workbench_migration_paths.rewrite_document` unchanged; a
document carrying a binding below v3 is **mixed** and refused.

A ``cwd``, session root or runtime root that stays absolute is not a warning:
importing it would point the new deployment at a directory on the old machine.
Such a preview refuses the whole package (``code=unresolved_binding``), and
because a preview writes nothing the target's bytes are unchanged.

A binding is an intermediate spelling, not what a restore writes. After the
mode's rule and the overrides, every document is **materialised**
(:func:`super_agent.deployment_bindings.materialize`): ``root://`` becomes the
target root, ``project://<key>/rules`` becomes ``<target>/projects/<key>/rules``,
and the two places the target cannot derive -- a project's ``cwd`` and the
session root -- come from ``--remap``/``--session-root``. A binding with no
answer refuses the order (``code=unmaterialized``) rather than guessing the old
machine's path, and no protocol token reaches the target.

The answer never carries the ``auth`` payload's body -- only its file count and
the boolean "this package holds credentials" -- and the planned bytes are not
put in the result either: a ``json.dumps`` of bytes raises ``TypeError``.
:func:`planned_bytes` recomputes them for the caller that writes, from the same
package and the same rule.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import deployment_bindings as bindings
from . import deployment_manifest as manifest_mod
from . import deployment_paths as paths
from .workbench_backup_create import sha256_file
from .workbench_backup_paths import escape_reason, normalize
from .workbench_result import result

#: Payload directory the P2-1 writer puts the control plane under.
CONTROL_PREFIX = "control/"

#: The packaged documents a rewrite may touch, relative to ``control/``.
DOC_NAMES = ("config/agent.json", "engine.json", "allowlist.json",
             "allowlist.local.json")


def preview(package, target, *, remaps=None, session_root="") -> dict:
    """Verify ``package``, then answer what writing it into ``target`` would do.

    ``target`` is required for the same reason the 2b-1 preview requires it: a
    migration with no destination is not a preview of anything, and defaulting to
    a live root would make an accidental command rewrite the deployment.

    ``remaps`` is ``{dotted leaf: new absolute path}`` -- ``rust.cwd`` or
    ``paths.sessions_dir`` -- for a value whose new home is outside the package's
    record (a project moved to another directory). ``session_root`` overrides the
    session root the package declared. Both are applied by the **same** rule the
    write phase uses, because both are handed to :func:`planned_bytes` and a
    preview that bound one value while the write bound another would confirm
    something it does not do.
    """
    if not str(package or "").strip():
        return result("deployment_preview", ok=False, code="package_required",
                      errors=["deployment_preview 需要一个包目录：--package <path>"])
    if not str(target or "").strip():
        return result("deployment_preview", ok=False, code="target_required",
                      errors=["deployment_preview 需要目标根：--target <path>"])
    pkg, dest = Path(str(package)), Path(str(target))
    checked = manifest_mod.verify(pkg)
    if not checked["ok"]:
        return paths.verify_refusal(pkg, dest, checked)
    manifest = manifest_mod.read(pkg)
    overrides = _overrides(remaps, session_root)
    rows, path_errors = _rows(manifest, dest)
    docs = _plan_docs(pkg, manifest, dest, overrides)
    planned = _planned(docs["documents"], docs["touched"],
                       docs["target_rel"])
    conflicts, identical = _compare(pkg, dest, rows, planned)
    errors = list(path_errors) + [paths.error_line(row)
                                  for row in docs["errors"]]
    errors.extend(_unresolved_errors(docs["unresolved"]))
    if conflicts:
        errors.append(f"目标根有 {len(conflicts)} 个同名不同内容的文件：不覆盖"
                      "（逐个列在 evidence.conflicts）")
    evidence = _evidence(pkg, dest, manifest, rows, docs, conflicts, identical,
                         overrides)
    ok = not errors
    return result("deployment_preview", ok=ok,
                  code="ok" if ok else _code(conflicts, docs, path_errors),
                  evidence=evidence, errors=errors, warnings=docs["warnings"])


def planned_bytes(package, target, *, remaps=None, session_root="") -> dict:
    """``target rel -> bytes`` for the documents a restore would write.

    The caller that writes asks for this **after** a successful
    :func:`preview`, from the same package and target, so it gets exactly what
    the preview hashed without the bytes ever entering a result document. It
    re-reads the package rather than trusting a cached copy: a package edited
    between the two calls must not be written from the older bytes.
    """
    pkg, dest = Path(str(package)), Path(str(target))
    manifest = manifest_mod.read(pkg)
    docs = _plan_docs(pkg, manifest, dest,
                      _overrides(remaps, session_root))
    return _planned(docs["documents"], docs["touched"], docs["target_rel"])


def _code(conflicts, docs, path_errors) -> str:
    """The single word that names why this preview refuses."""
    if path_errors:
        return "path_escape"
    if docs["unresolved_required"]:
        return "unresolved_binding"
    if any(isinstance(row, dict) for row in docs["errors"]):
        return "unmaterialized"
    if conflicts:
        return "conflict"
    return "blocked"


def _rows(manifest: dict, dest: Path) -> tuple[list[dict], list[str]]:
    """``(rows, errors)``: every manifest member and where it would land.

    An entry with ``..``, a drive letter or a leading separator is refused here
    rather than joined: the manifest is a document an operator can edit, and a
    traversal entry is a write outside the target root.
    """
    out: list[dict] = []
    errors: list[str] = []
    for raw in manifest.get("files") or []:
        rel = normalize(raw.get("path"))
        reason = escape_reason(rel) or _join_problem(rel, dest)
        if reason:
            errors.append(f"清单路径不安全：{rel}（{reason}）")
            continue
        out.append({"path": rel, "target": target_rel(rel),
                    "sha256": str(raw.get("sha256") or "")})
    return out, errors


def _join_problem(rel: str, dest: Path) -> str:
    """Why ``dest/rel`` is not inside ``dest``; ``""`` when it is."""
    joined = dest / target_rel(rel)
    if bindings.escapes(joined.parent, dest):
        return "经符号链接越出目标根"
    if joined.is_symlink() and bindings.escapes(joined, dest):
        return "目标处是越界的符号链接"
    return ""


def target_rel(rel: str) -> str:
    """Forwarder: where a package member lands (the rule is in ``deployment_paths``)."""
    return paths.target_rel(rel)


def _overrides(remaps, session_root) -> dict:
    """``{dotted leaf: literal value}``, validated; raises ``ValueError``.

    A value is spelled the way this platform spells it (``Path`` then ``str``):
    the result reaches disk as an absolute path a shell here can use, and the
    separator is not a migration fact to be normalised away.
    """
    out: dict = {}
    for key, value in (remaps or {}).items():
        text = str(key or "").strip()
        target = str(value or "").strip()
        if not text or "." not in text:
            raise ValueError(f"--remap 需要 <key>.cwd=<目录> 形式，实际 {key!r}")
        if not target:
            raise ValueError(f"--remap {text} 的新目录为空")
        out[text] = str(Path(target))
    if str(session_root or "").strip():
        out["sessions_dir"] = str(Path(str(session_root).strip()))
    return out


def _plan_docs(pkg: Path, manifest: dict, dest: Path, overrides=None) -> dict:
    """Rewrite every deployment document; return docs, audit and the mode."""
    payload = pkg
    docs: dict[str, dict] = {}
    errors: list[str] = []
    for rel in DOC_NAMES:
        doc, problem = _read_doc(payload / CONTROL_PREFIX / rel)
        if problem:
            errors.append(f"{rel} {problem}")
        elif doc is not None:
            docs[rel] = doc
    session_root = next((_session_root(doc) for doc in docs.values()
                         if _session_root(doc)), "")
    projects = _projects(manifest, payload)
    out = bindings.rewrite_package(
        docs, source_root=_source(manifest), projects=projects,
        session_root=session_root, target_root=dest, root=dest,
        overrides=overrides or {})
    out["errors"] = errors + out["errors"]
    specs = paths.plan_specs(payload, projects, dest, _read_doc,
                             overrides)
    out["errors"].extend(specs["errors"])
    out["binding_errors"] = [row for row in out["errors"] if isinstance(row, dict)]
    out["documents"].update(specs["documents"])
    out["touched"].update(specs["documents"])
    out["unresolved_required"] = [row for row in out["unresolved"]
                                  if row.get("binding_required")]
    out["target_rel"] = {rel: paths.target_rel(f"control/{rel}")
                         for rel in out["documents"]}
    return out


def _read_doc(path: Path):
    """``(doc, problem)`` for one packaged document; ``(None, "")`` when absent.

    Absent is not a problem: ``allowlist.local.json`` is optional, and a package
    without it is ordinary.
    """
    if not path.is_file():
        return None, ""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"读不出：{type(exc).__name__}: {exc}"
    return (doc, "") if isinstance(doc, dict) else (None, "顶层不是 JSON 对象")


def _projects(manifest: dict, payload: Path) -> dict:
    """``key -> {cwd, rules, runtime}`` from the manifest and the packaged allowlist."""
    table = {row.get("key"): row for row in manifest.get("projects") or []
             if isinstance(row, dict)}
    allow = _read_doc(payload / CONTROL_PREFIX / "allowlist.json")[0] or {}
    entries = allow.get("projects") if isinstance(allow.get("projects"), dict) else {}
    out: dict[str, dict] = {}
    for key in sorted(k for k in table if k):
        row, entry = table[key], entries.get(key) or {}
        out[key] = {"cwd": str(entry.get("cwd") or ""),
                    "rules": str(row.get("rules") or ""),
                    "runtime": str(row.get("runtime_root") or "")}
    return out


def _session_root(doc: dict) -> str:
    """The declared session root of a packaged document, or ``""``."""
    for section, key in (("paths", "sessions_dir"), ("engine", "sessions_dir"),
                         ("sessions", "root"), ("session", "root")):
        value = (doc.get(section) or {}).get(key) if isinstance(
            doc.get(section), dict) else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _source(manifest: dict):
    """The source root the package recorded, as a path, or ``None``."""
    raw = str(((manifest.get("source") or {}).get("workbench")) or "").strip()
    return Path(raw) if raw else None


def _planned(documents: dict, touched: set, names: dict) -> dict:
    """``target rel -> bytes`` for the documents whose values changed.

    Only those: re-serialising an untouched document changes its bytes (key
    order, line endings) and would report a conflict with the file the package
    copied from it. Keyed by the target path because that is what ``_compare``
    looks up.
    """
    return {names[rel]: (json.dumps(documents[rel], indent=2,
                                        ensure_ascii=False)
                              + "\n").encode("utf-8")
            for rel in sorted(touched)}


def _compare(pkg: Path, dest: Path, rows: list[dict],
             planned: dict) -> tuple[list[dict], list[str]]:
    """``(conflicts, identical)``: target versus what would be written."""
    conflicts: list[dict] = []
    identical: list[str] = []
    for row in rows:
        here = dest / row["target"]
        if here.is_dir():
            conflicts.append({"path": row["target"],
                              "reason": "目标是目录，包里是文件"})
            continue
        if not here.is_file():
            continue
        want = sha_bytes(planned[row["target"]]) if row["target"] in planned \
            else row["sha256"]
        got = sha256_file(here)
        if want == got:
            identical.append(row["target"])
        else:
            conflicts.append({"path": row["target"], "reason": "同名不同内容",
                              "package": want, "target": got})
    conflicts.sort(key=lambda item: item["path"])
    return conflicts, sorted(identical)


def sha_bytes(raw: bytes) -> str:
    """``sha256:<hex>`` of bytes in memory: what an import will write."""
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _unresolved_errors(rows: list[dict]) -> list[str]:
    """One error per absolute value nothing could bind, mandatory ones first."""
    out = []
    for row in rows:
        label = "必须绑定" if row.get("binding_required") else "无法绑定"
        out.append(f"{row['file']}:{row['key']}={row['value']}（{label}）")
    return out


def _evidence(pkg: Path, dest: Path, manifest: dict, rows: list[dict],
              docs: dict, conflicts: list[dict], identical: list[str],
              overrides=None) -> dict:
    """Counts, the window and the conflict list; never the ``auth`` body."""
    window = manifest.get("retention") or {}
    auth = manifest.get("auth") or {}
    return {
        "package": str(pkg), "target": str(dest),
        "operation_id": manifest.get("operation_id"),
        "mode": docs["mode"],
        "retention": {key: window.get(key) for key in
                      ("history_days", "artifact_days", "measured_at",
                       "history_cutoff", "artifact_cutoff")},
        "files": len(rows),
        "projects": sorted(row.get("key") for row in manifest.get("projects") or []
                           if isinstance(row, dict)),
        "contains_credentials": bool(manifest.get("contains_credentials")),
        "auth_files": int(auth.get("files") or 0),
        "rewritten_files": sorted(docs["touched"]),
        "config_changes": docs["changes"],
        "unresolved": docs["unresolved"],
        "conflicts": conflicts,
        "identical": identical,
        "identical_count": len(identical),
        "overrides": dict(overrides or {}),
        "counts": manifest.get("counts") or {},
    }


__all__ = ["DOC_NAMES", "planned_bytes", "preview", "sha_bytes",
           "target_rel"]
