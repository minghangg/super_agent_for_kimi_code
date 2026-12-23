"""Writing **several** files as one change: import rules, or none (#179).

Why this module exists
----------------------
:func:`super_agent.workbench_config_write.transaction` owns one file's operation:
snapshot, staged swap, byte proof, rollback. A rule import is not one file — a
layer holds a directory of ``.md`` files — and the guarantee the page promises
(「导入后 ``rules/charters/`` git 状态干净」, and its converse: a refused import
leaves the deployment untouched) does not survive being repeated per file. Three
files written in a loop is three chances to stop halfway, and "half the rules
imported" is the worst state for a reader: some layers say the new thing and
some say the old.

So the whole change is preflighted before the first byte moves:

1. **every** target's directory must be writable, checked by writing a probe
   there — not by ``os.access``, which on Windows answers the directory's ACL and
   not the effective write;
2. the probe is removed before anything else happens, so a failed preflight
   leaves the tree exactly as it was (the same measurement 判据 5 asks of a
   preview);
3. only then does each file go through :class:`Journal`, and any failure rolls
   **all of them** back, newest first.

The snapshots live together in one directory under ``backups/`` — one import,
one place to look — which is why the journals are constructed with the same
label and their directories are siblings rather than one per file.

Nothing here decides what to write: the planner names the files.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import workbench_config_write as writer
from . import workbench_external_proof as external_proof
from .workbench_result import result


def _probe(directory: Path) -> str:
    """``""`` when ``directory`` accepts a write, else the sentence saying why.

    **Leaves nothing behind.** The first version created the directory with
    ``parents=True`` and only removed the probe file, so a refused import still
    left ``newlayer/sub/`` on disk — measured by QA (P1-2), and the kind of
    side effect a refusal must not have. Whatever this call creates, it removes
    again, deepest first, before returning.
    """
    probe = directory / ".safkc-write-probe"
    made: list[Path] = []
    try:
        missing = [parent for parent in [directory, *directory.parents]
                   if not parent.exists()]
        directory.mkdir(parents=True, exist_ok=True)
        made = [parent for parent in reversed(missing)
                if parent.is_dir() and parent != directory] + [directory]
        probe.write_bytes(b"")
    except OSError as exc:
        _prune_dirs(made)
        return f"{directory} 不可写（{type(exc).__name__}: {exc}）"
    finally:
        try:
            probe.unlink()
        except OSError:
            # Nothing was created (the mkdir or the write failed), or the probe
            # is already gone. Either way there is no leftover to clean, and a
            # cleanup failure here must not become the failure the caller reads:
            # the write refusal above is the fact that matters.
            pass
    _prune_dirs(made)
    return ""


def _external_preflight(target: Path) -> str:
    """Read-only check for an external target's parent (no probe file written)."""
    parent = target.parent
    if not parent.is_dir():
        ancestor = parent
        while ancestor.parent != ancestor and not ancestor.exists():
            ancestor = ancestor.parent
        if not ancestor.is_dir() or not os.access(ancestor, os.W_OK):
            return "外部目标父目录不可创建或不可写"
        return ""
    if not os.access(parent, os.W_OK):
        return "外部目标父目录不可写"
    return ""


def _is_credential(path: Path) -> bool:
    """Whether a file lands under an ``auth/`` directory (ruling §2 permissions)."""
    from . import workbench_config_io as io_mod

    return io_mod.under_auth(path)


def _restrict(path: Path) -> str:
    """Try ``0600`` on a credential file; return ``""`` or the sentence saying why not.

    Best effort on purpose: Windows honours the read-only bit rather than a POSIX
    mode, so a platform that cannot apply this must not fail the import — the
    refusal the operator needs is "this credential could not be written", not
    "this filesystem has no chmod". What it must not do is stay silent: ruling §2
    asks for tightened permissions, and an operator who reads "permissions
    tightened" while they were not has lost the only signal about it (QA
    cid 7386129629 P1-3).
    """
    try:
        os.chmod(path, 0o600)
    except (OSError, NotImplementedError) as exc:
        return (f"{path.name} 未能收紧为 0600（{type(exc).__name__}）："
                "Windows 上 chmod 只设只读位，请确认该文件不在共享目录")
    return ""


def _prune_dirs(created: list[Path]) -> None:
    """Remove directories the preflight created, deepest first, if still empty."""
    for directory in sorted(set(created), key=lambda p: len(p.parts), reverse=True):
        try:
            directory.rmdir()
        except OSError:
            # Not empty (something else lives there) or already gone: both are
            # reasons to leave it alone, and neither is a failure to report.
            continue


def write_many(files: list[dict], *, root, label: str) -> dict:
    """Write every ``{"path", "text"}`` in ``files``, or none of them.

    ``text`` may be ``str`` or ``bytes``: a migration package carries ``auth/``
    files, and a key file need not be valid UTF-8. A ``str`` is encoded as UTF-8
    by the journal; bytes go through untouched, so what a new machine reads back
    is what the old one had.

    Returns the ``config_apply`` shape: ``evidence.snapshot`` names the snapshot
    directory, ``evidence.written`` the files that landed. A refusal carries the
    preflight reason and nothing was touched.
    """
    if not files:
        return result("config_apply", ok=False, code="files_required",
                      errors=["没有要写入的文件"])
    problems = []
    seen: set[str] = set()
    for item in files:
        target = Path(item["path"])
        key = str(target.resolve()) if target.parent.exists() else str(target)
        if key in seen:
            problems.append(f"同一文件出现两次：{item.get('rel') or target.name}")
        seen.add(key)
        if not external_proof.within_root(root, target):
            problem = _external_preflight(target)
            if problem:
                problems.append(f"{item['rel']}：{problem}")
            continue
        empty = _probe(target.parent)
        if empty:
            problems.append(f"{item['rel']}：{empty}")
    if problems:
        return result("config_apply", ok=False, code="target_unwritable",
                      evidence={"problems": problems[:writer.ERROR_CAP]},
                      errors=["导入未写入任何文件：" + "；".join(problems[:5])])
    journals = []
    created: list[Path] = []
    warnings: list[str] = []
    try:
        for item in files:
            target = Path(item["path"])
            if not target.parent.exists():
                # Recorded so a refusal leaves no empty directories behind: the
                # probe creates them, and QA measured one surviving a refused
                # import (P1-2). Removed newest-first, only if still empty.
                created.append(target.parent)
            journal = writer.Journal(path=target, root=Path(root), label=label)
            journal.snapshot()
            journals.append(journal)
            journal.write(item.get("data") or item.get("text", ""))
            if _is_credential(target):
                note = _restrict(target)
                if note:
                    warnings.append(note)
    except writer.WriteError as exc:
        restored = _rollback(journals)
        _prune_dirs(created)
        return result("config_apply", ok=False, code="write_failed",
                      evidence={"restored": restored},
                      errors=[str(exc)])
    return result("config_apply", warnings=warnings, evidence={
        "written": [item["rel"] for item in files],
        "count": len(files),
        "snapshot": journals[0].snapshot_label() if journals else "",
        "revision_after": [_revision(Path(item["path"])) for item in files],
    })


def batch_facts(made: dict) -> dict:
    """What a batch reports back: the files that landed and its own warnings.

    A single-document apply reports its diff; a batch's fact is *which files* and
    *what the transaction noticed* (a chmod that did not take). Kept beside
    :func:`write_many` because it reads that function's answer, not the service's.
    """
    evidence = made.get("evidence") or {}
    return {"written": list(evidence.get("written") or []),
            "warnings": list(made.get("warnings") or [])}


def package_batch(body_plan: dict) -> list[dict]:
    """The batch a config import writes: its primary document plus the rest.

    The primary file is rendered from the plan (the page showed its per-field
    diff); the rest arrive whole in ``evidence.extra_files``. Kept here rather
    than in the service because it is this transaction's input shape.
    """
    primary = {"rel": body_plan["target"], "path": str(body_plan["path"]),
               "text": writer.dumps(body_plan["document"]).decode("utf-8")}
    return [primary,
            *(body_plan.get("extra_files") or []),
            *(body_plan.get("rules_files") or [])]


def apply_rules(root, body_plan: dict, *, restart: str) -> dict:
    """The service's ``config_apply`` answer for a rule import.

    Kept here rather than in the service because it is this transaction's own
    outcome: which files landed, where the snapshot is, and the one warning a
    directory-wide write needs — the global layer was not touched, and the
    running sessions still read the old charters.
    """
    made = write_many(body_plan["rules_files"], root=root, label="rules-import")
    if not made.get("ok"):
        return made
    evidence = dict(made["evidence"])
    evidence.update({"target": "rules", "restart": body_plan.get("restart", ""),
                     "summary": body_plan.get("summary", ""),
                     "rows": len(body_plan.get("changed") or [])})
    warnings = ["导入写工作仓层／项目层；全局层 rules/ 由 git 更新，本次未碰"]
    if body_plan.get("restart") == restart:
        warnings.append("改动**需重启引擎**才生效：在飞会话仍读旧章程")
    made["evidence"] = evidence
    made["warnings"] = warnings
    return made


def _rollback(journals) -> list[str]:
    """Undo every journal, newest first. Never raises; returns what was restored.

    Reverse order because the last file written is the one closest to the
    failure, and an operator reading the report follows the same path back.
    """
    restored: list[str] = []
    for journal in reversed(journals):
        touched = journal.rollback()
        restored.extend(touched)
    return restored


def _revision(path: Path) -> str:
    """A file's post-write revision, computed the way the config writes do."""
    from . import workbench_root

    return workbench_root.revision(path)


__all__ = ["apply_rules", "batch_facts", "package_batch", "write_many"]
