"""``backup_create``: a consistent snapshot, a manifest, and hashes (#81 里程碑 2a).

Why this module exists
----------------------
The backup is the one operation a migration is allowed to depend on (§6: "先有
可回退的备份"), so its failure modes are the ones that must be loud:

* **a half-written package that reports success** — the next `verify` fails on a
  machine that no longer has the source, and nobody can tell whether the source
  or the copy was wrong. The package is therefore built under a ``.stage-`` name
  and renamed only after its manifest is written and its own hashes re-read.
* **a "complete" package taken while an engine was writing** — bytes copied
  mid-round are a torn state that verifies clean against the hashes taken from
  the same torn bytes. The live check comes first, and a live engine yields
  ``config_only`` (accepted by the caller) or a refusal, never a silent "full".
* **a credential inside the package** — see :mod:`workbench_backup_plan`.

The manifest is the package's only index. Nothing is discovered by walking
``files/`` at verify time: a file that is present but unlisted is exactly the
"someone added something" case §10-5 requires a refusal for.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from pathlib import Path

from . import pidlock
from .workbench_backup_plan import walk
from .workbench_result import result

#: Format version of ``manifest.json`` itself. Separate from the workbench
#: ``schema_version`` it records: one is "how to read this package", the other is
#: "which rules wrote the configuration inside it".
FORMAT_VERSION = 1

#: The manifest's own name, and the directory the payload lives in.
MANIFEST_NAME = "manifest.json"
PAYLOAD_DIR = "files"

#: Prefix of a package directory. The timestamp makes two runs sort naturally and
#: the operation id ties the directory to the result that reported it.
PKG_PREFIX = "wb-backup-"

#: Bytes read per chunk. Small enough that a large ``events.jsonl`` does not get
#: read into memory twice, large enough that the syscall overhead disappears.
CHUNK = 1 << 20


def sha256_file(path) -> str:
    """``sha256:<hex>`` of a file's bytes, streamed."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def live_engine(root) -> dict:
    """The engine holding ``<root>/data``, or ``{}`` when none is alive.

    Two layers, both from :mod:`super_agent.pidlock` so there is no second
    liveness rule in this repository: the pid must be alive **and** its command
    line must still hash to the recorded one. A stale pid file (the engine died)
    is not a holder — refusing there would make every backup after a crash
    impossible, which is precisely when a backup is worth most.
    """
    data = Path(root) / "data"
    lock = pidlock.PidLock(data / "engine.pid")
    info = lock.read()
    if not info:
        return {}
    if lock.is_stale(info):
        return {}
    return {"pid": info.get("pid"), "started_at": info.get("started_at"),
            "path": str(lock.path)}


def create(root, *, out=None, mode: str = "auto",
           clock=time.time) -> dict:
    """Snapshot ``root`` into a new package under ``out``.

    ``mode``: ``auto`` takes a full backup unless an engine is live, in which
    case it falls back to ``config_only`` **and says so** (``code=config_only``,
    ``ok=True``); ``full`` refuses instead (``code=engine_live``, ``ok=False``);
    ``config_only`` takes the limited one regardless.

    The consistency lock is the engine's own ``data/engine.pid``: holding it is
    not possible from here without pretending to be an engine, so a *live* holder
    is the answer to "can a consistent snapshot be taken" — no. That refusal is
    the requirement (§5), not a limitation of this implementation.
    """
    base = Path(root)
    if not base.is_dir():
        return result("backup_create", ok=False, code="root_missing",
                      errors=[f"工作台根不存在或不是目录：{base}"])
    out_dir = Path(out) if out else base / "backups"

    holder = live_engine(base)
    warnings: list[str] = []
    if holder and mode == "full":
        return result("backup_create", ok=False, code="engine_live",
                      evidence={"root": str(base), "holder": holder},
                      errors=[(f"引擎在跑（pid={holder['pid']}，{holder['path']}）："
                               "此时的一致性快照是撕裂态，拒绝产出「完整」包。"
                               "停引擎后重跑，或用 mode=config_only 只备份配置")])
    if holder:
        mode = "config_only"
        warnings.append(f"引擎在跑（pid={holder['pid']}）：只备份配置"
                        f"（code=config_only），运行态未纳入")
    elif mode == "auto":
        mode = "full"
    if mode not in ("full", "config_only"):
        return result("backup_create", ok=False, code="bad_mode",
                      errors=[f"mode 只能是 auto/full/config_only，实际 {mode!r}"])

    included, directories, excluded = walk(base, mode=mode,
                                           trash_path=trash_rel(base))
    if not included and mode == "full":
        return result("backup_create", ok=False, code="nothing_to_back_up",
                      evidence={"root": str(base), "excluded": _pairs(excluded)},
                      errors=[f"{base} 里没有可备份的文件：这不是一个装好的工作台"])

    op_id = result("backup_create")["operation_id"]
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock()))
    name = f"{PKG_PREFIX}{stamp}-{op_id}"
    final = out_dir / name
    stage = out_dir / f".stage-{name}"
    try:
        entries = _write_payload(base, stage, included)
    except OSError as exc:
        _discard(stage)
        return result("backup_create", ok=False, code="write_failed",
                      evidence={"root": str(base), "target": str(final)},
                      errors=[f"写备份包失败（{stage}）：{type(exc).__name__}: {exc}"])
    for rel in directories:
        # A directory the source had empty. ``files/`` cannot express it, so it
        # is materialised here rather than left to the restore step (QA P1-1).
        (stage / PAYLOAD_DIR / rel).mkdir(parents=True, exist_ok=True)
    manifest = {
        "format_version": FORMAT_VERSION,
        "operation_id": op_id,
        "created_at": _iso(clock()),
        "workbench": {"root": str(base), "schema_version": _schema_version(base)},
        "mode": mode,
        "source": {"version": _package_version()},
        "contains_credentials": False,
        "counts": {"files": len(entries),
                   "bytes": sum(int(e["bytes"]) for e in entries),
                   "directories": len(directories)},
        "files": entries,
        "directories": directories,
        "excluded": _pairs(excluded),
    }
    try:
        (stage / MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8")
        os.replace(stage, final)
    except OSError as exc:
        _discard(stage)
        return result("backup_create", ok=False, code="write_failed",
                      evidence={"root": str(base), "target": str(final)},
                      errors=[(f"写 manifest 或改名失败（{final}）："
                               f"{type(exc).__name__}: {exc}")])
    evidence = {
        "root": str(base), "package": str(final), "mode": mode,
        "counts": manifest["counts"], "contains_credentials": False,
        "excluded": len(excluded),
        "excluded_reasons": _reason_counts(excluded),
    }
    code = "config_only" if mode == "config_only" else "ok"
    return result("backup_create", code=code, evidence=evidence,
                  operation_id=op_id, warnings=warnings)


def _write_payload(base: Path, stage: Path, included: list[str]) -> list[dict]:
    """Copy ``included`` under ``stage/files`` and return the manifest entries.

    The digest is taken from the **destination**, not the source: a file that
    changed between "decide to copy" and "copy finished" then hashes to what the
    package actually holds, and `verify` compares like with like. Sourcing the
    digest from the original would make every such change look like tampering.
    """
    entries: list[dict] = []
    payload = stage / PAYLOAD_DIR
    payload.mkdir(parents=True, exist_ok=True)
    for rel in included:
        source = base / rel
        target = payload / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        entries.append({"path": rel, "bytes": target.stat().st_size,
                        "sha256": sha256_file(target)})
    return entries


def _discard(stage: Path) -> None:
    """Remove a half-built package. Best effort: the original failure stands."""
    shutil.rmtree(stage, ignore_errors=True)


def _pairs(rows) -> list[dict]:
    return [{"path": path, "reason": rule} for path, rule in rows]


def _reason_counts(rows) -> dict:
    counts: dict[str, int] = {}
    for _path, rule in rows:
        counts[rule] = counts.get(rule, 0) + 1
    return counts


def trash_rel(base: Path) -> str:
    """The configured recycle bin as an **exact relative path**, or ``""``.

    Exact, not a name: :func:`super_agent.workbench_backup_plan.walk` excludes one
    directory, and matching a name at any depth dropped business data that
    happened to share it (QA P0-4). A bin outside ``base`` answers ``""`` — it is
    not below the root, so nothing there can be packed by accident.

    An unreadable document answers the default: this is a backup, and refusing to
    pack because the bin's address will not parse would be a worse failure than
    excluding the default directory.
    """
    from . import agent_config, workbench_trash

    config = base / "config" / "agent.json"
    doc: dict = {}
    if config.is_file():
        try:
            doc = agent_config.peek(config)
        except agent_config.AgentConfigError:
            doc = {}
    path, _source = workbench_trash.for_document(doc, root=base)
    return workbench_trash.relative_to(path, base)


def _schema_version(base: Path) -> int | None:
    """``schema_version`` recorded in the package: read, never assumed."""
    from . import agent_config

    config = base / "config" / "agent.json"
    if not config.is_file():
        return None
    try:
        return agent_config.peek(config).get("schema_version")
    except agent_config.AgentConfigError:
        return None


def _package_version() -> str:
    from . import __version__

    return __version__


def _iso(now: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


__all__ = ["CHUNK", "FORMAT_VERSION", "MANIFEST_NAME", "PAYLOAD_DIR", "PKG_PREFIX",
           "create", "live_engine", "sha256_file", "trash_rel"]
