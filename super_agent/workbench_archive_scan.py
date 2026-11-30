"""``archive_scan``: what *would* be archived, and nothing else (#81 2b-2, §7).

Why this module exists
---------------------
§7 makes archiving a two-step decision — "归档先列清单" — and the list is only
worth reading if producing it cannot change anything. So this module is a pure
reader: it walks a source directory, hashes what it finds, asks the guard which
files are claimed, and returns a plan. It creates no directory and writes no
file.

The candidate rule, in the order applied (first refusal wins, and the reason
travels with the file so the operator can act on it):

1. **the path must be a package-grade relative path** — :func:`escape_reason`
   from :mod:`super_agent.workbench_backup_paths`, the one definition in this
   repository (裁决 7247703272 硬约束一). A second path rule would drift from the
   one 2a's verifier uses, and two answers to "is this inside?" is how a file
   gets archived from outside the root.
2. **the resolved file must still live under the source** — a symlink or a
   junction that points elsewhere is not a candidate (设计稿 §9).
3. **the writer's exclusion table** — :func:`is_excluded` and
   :func:`scan_file` from :mod:`super_agent.workbench_backup_plan`. A ``*.tmp``,
   a lock file or a credential carrier is never archive material, and reusing
   2a's table means "what a backup refuses to ship" and "what an archive refuses
   to keep" cannot disagree.
4. **the claim guard** — an active Assignment or a pin, from
   :mod:`super_agent.workbench_archive_guard`.

Counts, bytes and hashes are the plan's substance because they are the thing
``archive_apply`` reconciles against (§7, 裁决 硬判据 1). Empty directories are
not candidates: §7 counts *files*, and an archive that reproduced directory
structure would have to invent a rule for "which empty directory is worth
keeping".

Two kinds, one table
-------------------
§2 of the redesign names two archive subjects — ``archive/issues`` for process
records and ``archive/artifacts`` for evidence worth keeping — and each takes its
material from a different live directory. The table below is that mapping, kept
here rather than derived, so "where does an archive read from" has one answer.
``source`` may be overridden per call; nothing is inferred.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from . import workbench_archive_guard
from .workbench_backup_paths import escape_reason
from .workbench_backup_plan import is_excluded, scan_file
from .workbench_result import result

#: ``kind -> (live source directory, archive directory)``, both relative to the
#: workbench root. ``handoff`` holds the process records §2 calls 私有交接;
#: ``archive/artifacts`` is where §2 says evidence lives.
#:
#: The artifacts source used to be the literal ``"trash"``. Since #151 P3 the
#: bin's address is configurable, so the *table* keeps the default name (a
#: deployment that configures nothing resolves here) and
#: :func:`super_agent.workbench_archive.archive_scan` passes the configured path
#: down as ``source`` with :data:`DECLARED_SOURCE` set.
KINDS = {
    "issues": ("handoff", "archive/issues"),
    "artifacts": ("trash", "archive/artifacts"),
}

#: Bytes read per chunk when hashing. Same size 2a uses, so both writers hold the
#: same file in memory the same way.
CHUNK = 1 << 20


def sha256_file(path) -> str:
    """``sha256:<hex>`` of a file's bytes, streamed.

    Defined here rather than imported from :mod:`workbench_backup_create` for one
    reason: that module's copy belongs to packages, and a read-only archive
    scanner that imported the backup writer would drag a writer into a reader's
    import graph. The digest format is the same string, which is what
    reconciliation needs.
    """
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            digest.update(chunk)
    return "sha256:" + digest.hexdigest()


def scan(kind, *, root, source=None, sanctioned: bool = False) -> dict:
    """List archive candidates for ``kind``. Reads only.

    ``ok=False`` when the *decision* cannot be made (unknown kind, a source that
    is not a directory, an unreadable assignment index). A source directory that
    exists and holds nothing is ``ok=True, code="empty"``: "there is nothing to
    archive" is an answer, not a fault.

    ``sanctioned`` is set by the caller when ``source`` came from the
    **deployment's own configuration** (``paths.trash_root``, #151 P3) rather
    than from ``--from``. A configured bin outside the root is the operator's
    decision and is allowed; an ad-hoc override still has to be inside, because
    "archive whatever directory I name" is how an external tree gets moved into
    a workbench's archive by a typo.

    On success the plan travels as ``out["plan"]`` — a command writes it to a file
    for ``archive-apply``, an in-process caller uses it directly. A refusal has no
    plan, so nothing can be applied from a scan that never answered.
    """
    if kind not in KINDS:
        return result("archive_scan", ok=False, code="bad_kind",
                      evidence={"kinds": sorted(KINDS)},
                      errors=[f"kind 只能是 {', '.join(sorted(KINDS))}，实际 {kind!r}"])
    base = Path(root)
    if not base.is_dir():
        return result("archive_scan", ok=False, code="root_missing",
                      errors=[f"工作台根不存在或不是目录：{base}"])
    default_source, target_rel = KINDS[kind]
    src = Path(source) if source else base / default_source
    target = base / target_rel
    empty = {"kind": kind, "root": str(base), "source": str(src),
             "target": str(target), "counts": _counts(), "files": [],
             "blocked": [], "unclaimed": 0}
    # The inside-the-root rule is checked **before** existence: an archive source
    # outside the root is refused whether or not it happens to exist, and an
    # ``--from`` that points at a real external tree must not pass by looking
    # empty. Only a source the deployment itself configured is sanctioned.
    try:
        src_resolved = src.resolve()
        base_resolved = base.resolve()
        refused = _source_problem(src_resolved, base_resolved, target,
                                  sanctioned=sanctioned)
    except OSError as exc:
        return result("archive_scan", ok=False, code="source_unreadable",
                      evidence={"source": str(src)},
                      errors=[f"解析来源目录失败：{type(exc).__name__}: {exc}"])
    if refused:
        code, why = refused
        return result("archive_scan", ok=False, code=code,
                      evidence={"source": str(src), "root": str(base)},
                      errors=[why])
    if not src.is_dir():
        return result("archive_scan", code="empty", evidence=empty,
                      warnings=[f"来源目录不存在：{src}（没有可归档的 {kind}）"])
    if refused:
        code, why = refused
        return result("archive_scan", ok=False, code=code,
                      evidence={"source": str(src), "root": str(base)},
                      errors=[why])
    try:
        active = workbench_archive_guard.active_ids(base)
    except workbench_archive_guard.ClaimIndexUnreadable as exc:
        return result("archive_scan", ok=False, code="claims_unreadable",
                      evidence={"root": str(base)}, errors=[str(exc)])

    files: list[dict] = []
    blocked: list[dict] = []
    unclaimed = 0
    present = {path for path in src_resolved.rglob("*") if path.is_file()}
    for path in sorted(src_resolved.rglob("*")):
        rel = path.relative_to(src_resolved).as_posix()
        if path.is_dir():
            continue
        decision = (_refusal(path, rel, src_resolved, active)
                    or workbench_archive_guard.inherited_reason(path, present, active))
        if decision:
            blocked.append({"path": rel, "reason": decision})
            continue
        try:
            files.append({"path": rel, "bytes": path.stat().st_size,
                          "sha256": sha256_file(path)})
        except OSError as exc:
            blocked.append({"path": rel,
                            "reason": f"unreadable: {type(exc).__name__}: {exc}"})
            continue
        if not workbench_archive_guard.sidecar_for(path).is_file():
            unclaimed += 1
    counts = _counts(files, blocked)
    plan = {"kind": kind, "root": str(base_resolved),
            "source": str(src_resolved), "target": str(target.resolve()),
            "files": files, "counts": counts, "blocked": blocked,
            "unclaimed": unclaimed}
    plan["digest"] = digest(plan)
    out = result("archive_scan", code="ok" if files else "empty",
                 evidence=dict(plan), warnings=_warnings(counts, blocked, unclaimed))
    if files:
        out["plan"] = plan
    return out


def _source_problem(src: Path, base: Path, target: Path, *, sanctioned: bool = False):
    """``(code, reason)`` when the source is not archivable; ``None`` when fine.

    ``sanctioned`` skips the inside-the-root rule only. Overlap with the archive
    target is still refused: "the bin is the archive" would make a copy of itself
    forever, whatever the configuration says.
    """
    if not sanctioned and not _inside(src, base):
        return ("source_outside_root",
                f"来源目录不在工作台根内：{src}（拒绝归档工作台之外的树）")
    try:
        target_resolved = target.resolve()
    except OSError:
        return None
    if _overlaps(src, target_resolved):
        return ("source_is_target",
                (f"来源与归档目录重叠：{src} → {target_resolved}"
                 "（不能把归档再归档一次，也不能归档到自身之下）"))
    return None


def _refusal(path: Path, rel: str, src: Path, active: set[str]) -> str:
    """Why ``path`` is not a candidate; ``""`` when it is one."""
    if path.is_symlink() or _is_junction(path):
        return "is_link: 符号链接／junction 不归档（设计稿 §9）"
    if not path.is_file():
        return "not_a_file"
    reason = escape_reason(rel)
    if reason:
        return f"path_escape: {reason}"
    try:
        if not _inside(path.resolve(), src):
            return "outside_source: 解析后不在来源目录内（链接指向外部）"
    except OSError as exc:
        return f"unresolvable: {type(exc).__name__}"
    rule = is_excluded(rel)
    if rule:
        return f"excluded: {rule}"
    carrier = scan_file(path)
    if carrier:
        return f"credential_carrier: {carrier}"
    return workbench_archive_guard.block_reason(path, active)


def _is_junction(path: Path) -> bool:
    """True for a Windows junction. ``Path.is_junction`` exists from 3.12 only."""
    probe = getattr(path, "is_junction", None)
    if probe is not None:
        return bool(probe())
    try:
        return bool(os.path.islink(path))
    except OSError:
        return False


def _key(value: Path) -> str:
    """One comparison spelling for a path on this platform."""
    return os.path.normcase(str(value)).replace("\\", "/").rstrip("/")


def _inside(path: Path, base: Path) -> bool:
    """True when ``path`` equals ``base`` or sits below it."""
    here, root = _key(path), _key(base)
    return here == root or here.startswith(root + "/")


def _overlaps(one: Path, other: Path) -> bool:
    """True when either directory contains the other."""
    return _inside(one, other) or _inside(other, one)


def _counts(files=None, blocked=None) -> dict:
    files = files or []
    blocked = blocked or []
    return {"files": len(files),
            "bytes": sum(int(row["bytes"]) for row in files),
            "blocked": len(blocked)}


def _warnings(counts: dict, blocked: list[dict], unclaimed: int = 0) -> list[str]:
    """What the operator must know before confirming: blocks, and unknown origin.

    §7 lists "未知来源" beside assignments and pins as a thing that stops a move.
    This tool has no registry to ask, so an unclaimed file is *reported* rather
    than refused: the scan is how an operator decides, and refusing every file
    without a sidecar would make archiving a pre-existing tree impossible. The
    count is what makes the choice visible instead of silent.
    """
    out: list[str] = []
    if blocked:
        reasons: dict[str, int] = {}
        for row in blocked:
            rule = str(row["reason"]).split(":", 1)[0]
            reasons[rule] = reasons.get(rule, 0) + 1
        summary = ", ".join(f"{rule}={count}" for rule, count in sorted(reasons.items()))
        out.append(f"{counts['blocked']} 个文件不可归档（{summary}）："
                   "见 evidence.blocked，源文件未改动")
    if unclaimed:
        out.append(f"{unclaimed} 个文件没有 sidecar 归属记录（未知来源，照常归档）："
                   "要阻止移动，给同名 .json 写 assignment_id 或 retention.pinned")
    return out


def digest(plan: dict) -> str:
    """Stable token over everything that decides an apply's outcome.

    ``blocked`` is folded in because a pin added between scan and apply changes
    what may move; apply must see that as a stale plan rather than as a silent
    omission. ``counts`` is derived from ``files`` and is left out: two spellings
    of one fact in a digest turns a harmless difference into "tampered".
    """
    body = {"kind": plan.get("kind"), "source": plan.get("source"),
            "target": plan.get("target"), "files": plan.get("files") or [],
            "blocked": plan.get("blocked") or []}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False,
                     separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(raw).hexdigest()[:16]


__all__ = ["CHUNK", "KINDS", "digest", "scan", "sha256_file"]
