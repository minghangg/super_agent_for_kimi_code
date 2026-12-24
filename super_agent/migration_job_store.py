"""Persistent storage paths/status/receipt helpers for migration jobs (V4 §7.3)."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from . import deployment_external as external_mod
from . import deployment_manifest as manifest_mod
from . import deployment_plan as plan_mod
from . import workbench_runtime_paths as runtime_paths
from .workbench_result import result

JOBS_DIR = "migration-jobs"
RECEIPT_NAME = "migration-receipt.json"
_SAFE_RE = __import__("re").compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")


def _canon(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _hash(value) -> str:
    return hashlib.sha256(_canon(value)).hexdigest()


def _sha_file(path: Path) -> str:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _doc_at(root: Path) -> dict:
    doc, _problem = plan_mod.read_doc(Path(root) / "config" / "agent.json")
    return doc if isinstance(doc, dict) else {}


def controller_runtime_root(root, runtime_root=None, *, doc: dict | None = None) -> Path:
    base = Path(root).resolve()
    if runtime_root:
        return Path(runtime_root).expanduser().resolve()
    document = doc if isinstance(doc, dict) else _doc_at(base)
    engine_doc, _ = plan_mod.read_doc(base / "engine.json")
    return runtime_paths.state_root(base, document,
                                    engine_doc=engine_doc if isinstance(engine_doc, dict) else {})



def jobs_root(root, runtime_root=None, *, doc=None) -> Path:
    return controller_runtime_root(root, runtime_root, doc=doc) / JOBS_DIR



def job_dir(root, job_id, runtime_root=None, *, doc=None) -> Path:
    if not _SAFE_RE.match(str(job_id or "")):
        raise ValueError(f"非法 job_id：{job_id!r}")
    return jobs_root(root, runtime_root, doc=doc) / str(job_id)



def _write_json(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True)
                   + chr(10), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _read_json(path: Path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _event(job_path: Path, event: str, **fields) -> None:
    row = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "event": str(event), **fields}
    try:
        with open(Path(job_path) / "events.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + chr(10))
    except OSError:
        pass


def safe_label(controller_root, value) -> str:
    """A path label that carries no external absolute path."""
    if value in (None, ""):
        return ""
    text = str(value)
    try:
        base = Path(controller_root).resolve()
        candidate = Path(text).expanduser()
        candidate = candidate if candidate.is_absolute() else base / candidate
        rel = candidate.resolve().relative_to(base)
        return rel.as_posix() or "."
    except (ValueError, OSError):
        return f"external:{Path(text).name}"



def package_digest(package) -> str:
    """Stable digest of a migration package (its manifest bytes)."""
    try:
        return "sha256:" + hashlib.sha256(
            (Path(package) / manifest_mod.MANIFEST_NAME).read_bytes()).hexdigest()
    except OSError:
        return ""



def target_fingerprint(target) -> str:
    """``clean`` for absent/empty targets, else a digest of the target tree."""
    path = Path(str(target))
    if not path.exists():
        return "clean"
    if not path.is_dir():
        return "not_a_directory"
    entries = sorted(item.relative_to(path).as_posix()
                     for item in path.rglob("*") if item.is_file())
    if not entries:
        return "clean"
    rows = [[rel, _sha_file(path / rel)] for rel in entries]
    return "nonempty:" + _hash(rows)



def control_revisions(root, *, env=None) -> dict:
    """Hashes of the control files a migration plan binds (no secrets)."""
    from . import workbench_engine_config as engine_mod

    base = Path(root).resolve()
    doc = _doc_at(base)
    engine_ctx = engine_mod.resolve(base)
    paths = external_mod.active_paths(base, doc, engine_ctx, env=env)
    out: dict[str, str] = {}
    agent_path = base / "config" / "agent.json"
    if agent_path.is_file():
        out["config/agent.json"] = _sha_file(agent_path)
    ui_path = base / "config" / "workbench_ui.json"
    if ui_path.is_file():
        out["config/workbench_ui.json"] = _sha_file(ui_path)
    for kind, path in sorted(paths.items()):
        if path is None or not Path(path).is_file():
            continue
        label = safe_label(base, path)
        out[f"{kind}:{label}"] = _sha_file(Path(path))
    return out



def query_command(controller_root, job_id) -> str:
    return (f"python -m super_agent.migration status --root "
            f"{Path(controller_root)} --job {job_id}")



def read_status(controller_root, job_id, *, runtime_root=None) -> dict | None:
    base = Path(str(controller_root or "")).expanduser().resolve()
    runtime = controller_runtime_root(base, runtime_root)
    try:
        job_path = job_dir(base, job_id, runtime)
    except ValueError:
        return None
    return _read_json(job_path / "status.json")



def list_jobs(controller_root, *, runtime_root=None) -> list[dict]:
    try:
        root = jobs_root(controller_root, runtime_root)
    except OSError:
        return []
    if not root.is_dir():
        return []
    out = []
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or not _SAFE_RE.match(entry.name):
            continue
        status = _read_json(entry / "status.json")
        if status is not None:
            out.append(status)
    out.sort(key=lambda row: str(row.get("created_at") or row.get("job_id") or ""),
             reverse=True)
    return out



def list_packages(root, *, env=None) -> list[dict]:
    """Migration package directories (with manifest.json) under import roots."""
    base = Path(str(root)).resolve()
    out = []
    for allow in runtime_paths.import_roots(base, env=env):
        if not allow.is_dir():
            continue
        for entry in sorted(allow.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            if not manifest_mod.exists(entry):
                continue
            manifest = _read_json(entry / manifest_mod.MANIFEST_NAME) or {}
            out.append({"label": safe_label(base, entry), "name": entry.name,
                        "operation_id": manifest.get("operation_id", ""),
                        "mode": manifest.get("mode", ""),
                        "created_at": manifest.get("created_at", "")})
    return out



def read_receipt(root, doc: dict | None = None, runtime_root=None) -> dict:
    """Read the target's read-only completion receipt, or ``{}``."""
    base = Path(str(root)).resolve()
    runtime = controller_runtime_root(base, runtime_root,
                                      doc=doc if isinstance(doc, dict) else None)
    data = _read_json(runtime / RECEIPT_NAME)
    return data if isinstance(data, dict) else {}



def write_receipt(target, *, job_id, package_hash, target_page_url, postcheck,
                  runtime_root=None, state="completed") -> str:
    """Write the read-only completion copy into the target's runtime root."""
    base = Path(str(target)).resolve()
    runtime = controller_runtime_root(base, runtime_root)
    runtime.mkdir(parents=True, exist_ok=True)
    data = {
        "schema_version": 1, "read_only": True, "state": state,
        "job_id": str(job_id), "package_hash": str(package_hash or ""),
        "target_page_url": str(target_page_url or ""),
        "postcheck": postcheck if isinstance(postcheck, dict) else {},
        "completed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    path = runtime / RECEIPT_NAME
    _write_json(path, data)
    return str(path)



__all__ = ["JOBS_DIR", "RECEIPT_NAME", "_SAFE_RE", "controller_runtime_root", "jobs_root", "job_dir", "safe_label", "package_digest", "target_fingerprint", "control_revisions", "query_command", "read_status", "list_jobs", "list_packages", "read_receipt", "write_receipt"]
