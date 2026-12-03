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

from pathlib import Path

from . import workbench_config_write as writer
from .workbench_result import result


def _probe(directory: Path) -> str:
    """``""`` when ``directory`` accepts a write, else the sentence saying why."""
    probe = directory / ".safkc-write-probe"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"")
    except OSError as exc:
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
    return ""


def write_many(files: list[dict], *, root, label: str) -> dict:
    """Write every ``{"path", "text"}`` in ``files``, or none of them.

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
            problems.append(f"同一文件出现两次：{target}")
        seen.add(key)
        empty = _probe(target.parent)
        if empty:
            problems.append(f"{item['rel']}：{empty}")
    if problems:
        return result("config_apply", ok=False, code="target_unwritable",
                      evidence={"problems": problems[:writer.ERROR_CAP]},
                      errors=["导入未写入任何文件：" + "；".join(problems[:5])])
    journals = []
    try:
        for item in files:
            target = Path(item["path"])
            journal = writer.Journal(path=target, root=Path(root), label=label)
            journal.snapshot()
            journals.append(journal)
            journal.write(item["text"])
    except writer.WriteError as exc:
        restored = _rollback(journals)
        return result("config_apply", ok=False, code="write_failed",
                      evidence={"restored": restored},
                      errors=[str(exc)])
    return result("config_apply", evidence={
        "written": [item["rel"] for item in files],
        "count": len(files),
        "snapshot": journals[0].snapshot_label() if journals else "",
        "revision_after": [_revision(Path(item["path"])) for item in files],
    })


def package_batch(body_plan: dict) -> list[dict]:
    """The batch a config import writes: its primary document plus the rest.

    The primary file is rendered from the plan (the page showed its per-field
    diff); the rest arrive whole in ``evidence.extra_files``. Kept here rather
    than in the service because it is this transaction's input shape.
    """
    primary = {"rel": body_plan["target"], "path": str(body_plan["path"]),
               "text": writer.dumps(body_plan["document"]).decode("utf-8")}
    return [primary, *(body_plan.get("extra_files") or [])]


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


__all__ = ["apply_rules", "package_batch", "write_many"]
