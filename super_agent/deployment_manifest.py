"""The deployment package's manifest: what it holds, what it dropped, and why (P2-1).

Why this module exists
----------------------
:mod:`super_agent.workbench_backup_create` writes a *backup*: one workbench root,
one payload directory, one manifest. A **migration package** is a different
shape -- control files plus one directory per project, with per-file retention
windows -- and the two must not share a writer, because a backup that started
carrying a project split would restore a tree nobody configured.

What they *do* share is the primitive: the digest is
:func:`super_agent.workbench_backup_create.sha256_file`, so "the hash of these
bytes" has one definition in this repository. This module owns the rest of the
manifest: the schema, the retention window, and the verifier that answers
"do these bytes still match what was written".

Two rules the verifier keeps
----------------------------
* **the manifest is the only index.** A file present but unlisted is the
  "someone added something" case, and a listed file that is missing is the
  "someone removed something" case; both fail. Nothing is discovered by walking
  the payload and trusting it.
* **the window is recorded, not implied.** ``retention`` states the cutoffs that
  were applied and the wall clock they were measured against, so a later reader
  can tell "old rows were filtered" from "old rows never existed". A package
  whose manifest omits the window cannot be audited, only believed.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from .workbench_backup_create import sha256_file

#: Format version of ``manifest.json`` itself, separate from the workbench
#: ``schema_version`` it records: one is "how to read this package", the other is
#: "which rules wrote the configuration inside it".
FORMAT_VERSION = 1

#: The manifest's own name, and the optional credential payload's. Both live at
#: the package root; neither is part of ``files`` (a manifest cannot hash itself).
MANIFEST_NAME = "manifest.json"
AUTH_NAME = "auth-payload.json"

#: Timestamp fields a JSONL row may carry, in the order the streams use them.
TS_KEYS = ("ts", "time", "at", "created_at", "stored_at", "started_at")


def iso(now: float) -> str:
    """``now`` (epoch seconds) as the UTC second-resolution text the manifest uses."""
    return datetime.fromtimestamp(float(now), tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def parse_ts(value) -> float | None:
    """Epoch seconds for a timestamp field, or ``None`` when it is not one.

    Accepts the two shapes the streams actually write: an epoch number, and ISO
    8601 text with or without ``Z``. Anything else is "unknown age", which the
    callers keep and count rather than drop -- a row whose age cannot be read is
    not evidence that it is old.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def row_ts(row: dict) -> float | None:
    """The first timestamp a JSONL row carries, or ``None``."""
    for key in TS_KEYS:
        if key in row:
            stamp = parse_ts(row.get(key))
            if stamp is not None:
                return stamp
    return None


def keep_row(row: dict, cutoff: float) -> bool:
    """True when a row is inside the window. An undated row is kept."""
    stamp = row_ts(row)
    return True if stamp is None else stamp >= cutoff


def keep_path(path: Path, cutoff: float) -> bool:
    """True when a file's mtime is inside the window. An unreadable mtime is kept."""
    try:
        return Path(path).stat().st_mtime >= cutoff
    except OSError:
        return True


def filter_jsonl(path: Path, cutoff: float) -> tuple[int, int]:
    """``(kept_rows, dropped_rows)`` for a JSONL stream.

    A row that does not parse is **kept**: the file is a log, a torn last line is
    not a reason to lose the rows before it, and dropping an unreadable row would
    hide the corruption from whoever reads the package.
    """
    kept = dropped = 0
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0, 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            kept += 1
            continue
        if isinstance(row, dict) and not keep_row(row, cutoff):
            dropped += 1
        else:
            kept += 1
    return kept, dropped


def filtered_rows(path: Path, cutoff: float) -> str:
    """The stream's rows inside the window, as the text to write.

    Written by the copy step, not by :func:`filter_jsonl`: the counter and the
    writer have to agree about which rows survived, and a second parse that could
    pick a different row is exactly the drift this rule exists to prevent.
    """
    kept: list[str] = []
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            kept.append(line)
            continue
        if isinstance(row, dict) and not keep_row(row, cutoff):
            continue
        kept.append(line)
    return "\n".join(kept) + ("\n" if kept else "")


def retention(history_days: int, artifact_days: int, now: float) -> dict:
    """The window as the manifest records it: the numbers *and* the cutoffs."""
    return {
        "history_days": int(history_days),
        "artifact_days": int(artifact_days),
        "measured_at": iso(now),
        "history_cutoff": iso(now - int(history_days) * 86400),
        "artifact_cutoff": iso(now - int(artifact_days) * 86400),
        "policy": ("history streams and handoff keep history_days; artifacts keep "
                   "artifact_days; current state is always complete"),
    }


def entry(path: Path, rel: str) -> dict:
    """One ``files[]`` row: the relative path, its size, and its digest."""
    path = Path(path)
    return {"path": rel, "bytes": path.stat().st_size, "sha256": sha256_file(path)}


def payload_files(package: Path) -> list[str]:
    """Every file in ``package`` except the manifest and the credential payload.

    ``/``-joined and sorted, so two packages of the same tree list identically.
    """
    base = Path(package)
    skip = {MANIFEST_NAME, AUTH_NAME}
    out = []
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(base).as_posix()
        if rel not in skip:
            out.append(rel)
    return sorted(out)


def build(*, operation_id: str, created_at: str, mode: str, source: dict,
          window: dict, projects: list[dict], files: list[dict],
          excluded: list[dict], auth: dict) -> dict:
    """The manifest document. Keys are the contract a reader may rely on."""
    return {
        "format_version": FORMAT_VERSION,
        "operation_id": operation_id,
        "created_at": created_at,
        "mode": mode,
        "source": source,
        "retention": window,
        "projects": projects,
        "contains_credentials": bool(auth.get("files")),
        "auth": auth,
        "counts": {"files": len(files),
                   "bytes": sum(int(e["bytes"]) for e in files),
                   "projects": len(projects),
                   "excluded": len(excluded)},
        "files": files,
        "excluded": excluded,
    }


def write(package: Path, manifest: dict) -> Path:
    """Write ``manifest.json`` into ``package``; returns its path."""
    path = Path(package) / MANIFEST_NAME
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1,
                               sort_keys=True) + "\n", encoding="utf-8")
    return path


def read(package: Path) -> dict:
    """The parsed manifest; raises ``ValueError`` when it is missing or not an object."""
    path = Path(package) / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"没有 {MANIFEST_NAME}：{package} 不是一个迁移包") from None
    except (OSError, ValueError) as exc:
        raise ValueError(f"{MANIFEST_NAME} 读不出：{type(exc).__name__}: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{MANIFEST_NAME} 顶层不是对象")
    return data


def verify(package: Path) -> dict:
    """``{"ok", "problems", "evidence"}``: do the bytes match the manifest?

    Three answers, all failures: a **missing** listed file, a **changed** digest,
    and an **unlisted** file that is present. The third is the one a checksum-only
    verifier cannot see, and it is the shape "someone dropped a credential in"
    takes.
    """
    base = Path(package)
    problems: list[str] = []
    try:
        manifest = read(base)
    except ValueError as exc:
        return {"ok": False, "problems": [str(exc)], "evidence": {}}
    listed = {}
    for row in manifest.get("files") or []:
        if not isinstance(row, dict) or not row.get("path"):
            problems.append("manifest.files 有不是 {path,bytes,sha256} 的行")
            continue
        listed[str(row["path"])] = row
    on_disk = set(payload_files(base))
    for rel in sorted(listed):
        path = base / rel
        if rel not in on_disk:
            problems.append(f"缺文件：{rel}")
            continue
        actual = sha256_file(path)
        if actual != listed[rel].get("sha256"):
            problems.append(f"内容被改：{rel}（manifest {listed[rel].get('sha256')} "
                            f"≠ 实际 {actual}）")
    for rel in sorted(on_disk - set(listed)):
        problems.append(f"manifest 未登记的文件：{rel}")
    return {"ok": not problems, "problems": problems,
            "evidence": {"package": str(base),
                         "listed": len(listed), "on_disk": len(on_disk),
                         "operation_id": manifest.get("operation_id", ""),
                         "mode": manifest.get("mode", "")}}


def schema_version(root: Path) -> int | None:
    """``schema_version`` recorded in a workbench document: read, never assumed."""
    from . import agent_config

    config = Path(root) / "config" / "agent.json"
    if not config.is_file():
        return None
    try:
        return agent_config.peek(config).get("schema_version")
    except agent_config.AgentConfigError:
        return None


def package_version() -> str:
    """The distribution version, for the manifest's ``source`` block."""
    from . import __version__

    return __version__


def source(root: Path) -> dict:
    """The manifest's ``source`` block: version, workbench path, schema."""
    return {"version": package_version(), "workbench": str(root),
            "schema_version": schema_version(root)}


def evidence(root: Path, package: Path, mode: str, manifest: dict, auth: dict,
             projects: list[dict]) -> dict:
    """A result's ``evidence``: counts and policy, never a credential value."""
    counts: dict[str, int] = {}
    for row in manifest.get("excluded") or []:
        counts[row["reason"]] = counts.get(row["reason"], 0) + 1
    return {
        "root": str(root), "package": str(package), "mode": mode,
        "counts": manifest["counts"],
        "projects": [p["key"] for p in projects],
        "contains_credentials": manifest["contains_credentials"],
        "auth_files": auth["files"],
        "retention": {k: manifest["retention"][k]
                      for k in ("history_days", "artifact_days")},
        "excluded_reasons": counts,
    }


def digest_of(path: Path) -> str:
    """``sha256:<hex>`` of a whole file. Named here for the credential payload.

    The payload is hashed as one blob because its *contents* are values: the
    manifest may say how many files it carries and what the blob hashes to, and
    nothing else.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def exists(package: Path) -> bool:
    """True when ``package`` looks like a migration package (has a manifest)."""
    return (Path(package) / MANIFEST_NAME).is_file()


__all__ = [
    "AUTH_NAME",
    "FORMAT_VERSION",
    "MANIFEST_NAME",
    "TS_KEYS",
    "build",
    "digest_of",
    "entry",
    "evidence",
    "exists",
    "filter_jsonl",
    "filtered_rows",
    "iso",
    "keep_path",
    "keep_row",
    "parse_ts",
    "payload_files",
    "package_version",
    "read",
    "retention",
    "row_ts",
    "schema_version",
    "source",
    "verify",
    "write",
]
