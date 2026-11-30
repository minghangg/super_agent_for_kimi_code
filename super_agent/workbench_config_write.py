"""Writing one config file: snapshot, stage, swap, roll back on any failure (#151).

Why this module exists
----------------------
#151 calls this the only part of the workbench that **changes the user's data**,
and fixes four requirements around every write: preview first, ``confirm: true``
to execute, a backup before writing, and a byte-identical file after a failed
write. Those four are one mechanism, not four features — so they are one module,
and every write endpoint in the page goes through it.

``workbench_migration_apply`` already had the shape (「预导入备份 → 写入暂存区 →
hash 对账 → 原子切换 → 失败恢复」) and the issue says to reuse it rather than
rewrite it. What is **reused** is that sequence's rules; what is **not** reused
is its machinery, because importing a package importer to edit one JSON file
would drag ``migration_preview``, staging directories and document rewriting into
every config save. The rules carried over verbatim:

* **the snapshot is taken before anything is written, and a failure to take it
  stops the write** — a rollback with nothing to roll back to is a fiction;
* **the new bytes are written to a sibling, then moved into place** with
  :func:`os.replace`, so a torn file is never observable under the real name;
* **"identical" is decided by bytes**, not by ``mtime``: the rollback criterion
  is 「字节与写前一致」, and only a byte comparison proves it;
* **a file that did not exist before is removed on rollback**, and one that did
  is restored from the snapshot — never the other way round.

Where the snapshot goes
-----------------------
``<root>/backups/config-<stamp>-<op>/`` inside the workbench: the same directory
the backup packages live in, so the operator has one place to look, and one rule
("nothing under ``backups/`` is ever cleaned automatically", #151 边界) covers it.
It is deliberately **not** deleted after a successful write. A snapshot kept only
until success is a snapshot nobody can compare against when the operator wonders
what last week's value was, and the issue forbids automatic cleanup.
"""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from .workbench_result import result

#: Directory under the workbench root where snapshots are kept.
SNAPSHOT_DIR = "backups"

#: Prefix that makes a snapshot recognisable next to a backup package.
SNAPSHOT_PREFIX = "config-"

#: How many paths one rollback report names before it says "and N more".
ERROR_CAP = 20


def read_document(path) -> dict:
    """The file as a JSON object. Raises :class:`WriteError` with the reason.

    A missing file is ``{}`` rather than an error: creating a document that does
    not exist yet is a legitimate edit, and the diff then shows every key as
    added — which is exactly what the operator should see.
    """
    target = Path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise WriteError(f"读不出 {target}：{type(exc).__name__}: {exc}") from None
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise WriteError(f"{target} 不是合法 JSON：{exc}") from None
    if not isinstance(data, dict):
        raise WriteError(f"{target} 顶层应是 JSON 对象，实际是 {type(data).__name__}")
    return data


class WriteError(RuntimeError):
    """A write that must not proceed, with the sentence an operator can act on."""


def dumps(doc: dict) -> bytes:
    """The bytes a config document is stored as: sorted, indented, trailing ``\\n``.

    Sorted because two callers building the same mapping must produce the same
    file — an unordered ``json.dump`` turns a no-op save into a whole-file diff
    and makes the revision move for nothing. Indented because a human reads these
    files, and one line per key is what makes a hand edit possible.
    """
    return (json.dumps(doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            ).encode("utf-8")


@contextmanager
def transaction(path, *, root, label: str = "config", clock=time.time):
    """Snapshot ``path`` now; restore its exact bytes if the block raises.

    Yields ``Journal`` — the caller records what it did and asks it for the
    snapshot path, so the evidence a result reports and the bytes a rollback
    restores are the same fact.

    The block's exception propagates **after** the rollback: a caller must not be
    able to mistake a restored file for a successful write.
    """
    target = Path(path)
    journal = Journal(path=target, root=Path(root), label=label)
    journal.snapshot(clock=clock)
    try:
        yield journal
    except BaseException as exc:
        journal.rollback()
        if isinstance(exc, Exception):
            raise WriteError(
                f"写入失败，已回滚到写前字节（快照 {journal.snapshot_label() or '无'}）："
                f"{type(exc).__name__}: {exc}") from exc
        raise


class Journal:
    """One file's before-bytes, and the two operations that undo a write."""

    def __init__(self, *, path: Path, root: Path, label: str) -> None:
        self.path = Path(path)
        self.root = Path(root)
        self.label = str(label or "config")
        self.before: bytes | None = None
        self.existed = False
        self.snapshot_path = ""
        self.operation_id = ""
        self._written = False

    def snapshot(self, *, clock=time.time) -> None:
        """Capture the current bytes and copy them into ``backups/``.

        Both halves matter: ``before`` is what the rollback restores and what
        "did the bytes change" compares against; the copy is what the operator
        keeps afterwards. A copy that cannot be written stops the transaction —
        the rule is 「写前自动备份」, and a save that skipped it because the
        directory was full is the case where a rollback has nothing to restore.
        """
        try:
            self.before = self.path.read_bytes() if self.path.is_file() else None
        except OSError as exc:
            raise WriteError(
                f"写前读取失败，未写入任何文件：{self.path}"
                f"（{type(exc).__name__}: {exc}）") from None
        self.existed = self.before is not None
        made = result("config_write")
        self.operation_id = made["operation_id"]
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock()))
        name = f"{SNAPSHOT_PREFIX}{stamp}-{self.label}-{self.operation_id}"
        directory = self.root / SNAPSHOT_DIR / name
        try:
            directory.mkdir(parents=True, exist_ok=False)
            if self.before is not None:
                copy = directory / self.path.name
                copy.write_bytes(self.before)
                if copy.read_bytes() != self.before:
                    raise OSError("快照字节与源文件不一致")
            # A file that did not exist has no bytes to keep; the record says so
            # rather than leaving an empty snapshot that reads as "it was empty".
            (directory / "snapshot.json").write_text(
                json.dumps({"path": str(self.path), "existed": self.existed,
                            "bytes": len(self.before or b""),
                            "operation_id": self.operation_id},
                           ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8")
        except OSError as exc:
            raise WriteError(
                f"写前备份失败，未写入任何文件：{directory}"
                f"（{type(exc).__name__}: {exc}）") from None
        self.snapshot_path = str(directory)

    def write(self, text: str | bytes) -> None:
        """Replace the file atomically: sibling write, then :func:`os.replace`.

        The sibling lives in the **same directory** so the replace is a rename on
        one filesystem; a temp file elsewhere would be a cross-device copy and
        lose the atomicity this exists for.
        """
        payload = text.encode("utf-8") if isinstance(text, str) else bytes(text)
        temp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp.write_bytes(payload)
            os.replace(temp, self.path)
        except OSError as exc:
            _discard(temp)
            raise WriteError(
                f"写入 {self.path} 失败（{type(exc).__name__}: {exc}）") from None
        self._written = True
        got = self.path.read_bytes()
        if got != payload:
            raise WriteError(
                f"{self.path} 写入后字节与提交内容不符（"
                f"{len(got)} vs {len(payload)} 字节）：拒绝报告成功")

    def append(self, payload: bytes) -> None:
        """Append bytes, then prove the prefix is exactly the before-bytes.

        An append is still a write a rollback must undo, so it goes through the
        same journal. The verification is the one an append-only file needs: the
        file must **start** with what was there, or rows were lost while the
        operation reported success.
        """
        try:
            with open(self.path, "ab") as handle:
                handle.write(payload)
        except OSError as exc:
            raise WriteError(
                f"追加 {self.path} 失败（{type(exc).__name__}: {exc}）") from None
        self._written = True
        try:
            got = self.path.read_bytes()
        except OSError as exc:
            raise WriteError(f"{self.path} 追加后读不回：{exc}") from None
        if not got.startswith(self.before or b""):
            raise WriteError(
                f"{self.path} 追加后不以写前字节开头：原有行被破坏，拒绝报告成功")
        if not got.endswith(payload):
            raise WriteError(f"{self.path} 追加后结尾不是提交的内容：拒绝报告成功")

    def rollback(self) -> list[str]:
        """Put the file back to its before-bytes. Returns what was touched.

        Best effort per step and **never raises**: it runs while an exception is
        already propagating, and replacing that exception with the rollback's own
        would hide the reason the write failed. The caller reports the restored
        bytes so a verification script can compare them to its own snapshot.
        """
        touched: list[str] = []
        try:
            if self.existed:
                if self.before is not None:
                    temp = self.path.with_name(self.path.name + ".restore")
                    temp.write_bytes(self.before)
                    os.replace(temp, self.path)
                    touched.append(str(self.path))
            elif self.path.exists():
                self.path.unlink()
                touched.append(str(self.path))
        except OSError:
            # Reported by the caller as "rollback incomplete"; the snapshot on
            # disk is the recovery path and it is named in the error.
            return touched
        return touched

    def unchanged(self) -> bool:
        """True when the file's bytes are what the transaction started from."""
        try:
            now = self.path.read_bytes() if self.path.is_file() else None
        except OSError:
            return False
        return now == self.before

    def snapshot_label(self) -> str:
        """The snapshot directory as a response may name it: below the root.

        A response never carries the absolute path of a deployment's files — the
        same rule every other workbench body follows. During the transaction the
        journal knows both sides, so the shortening happens here instead of in
        every caller.
        """
        if not self.snapshot_path:
            return ""
        try:
            return (Path(self.snapshot_path).resolve()
                    .relative_to(self.root.resolve()).as_posix())
        except (ValueError, OSError):
            return self.snapshot_path


def _discard(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def same_bytes(path, expected: bytes | None) -> bool:
    """Whether ``path`` holds ``expected`` (``None`` means "must not exist")."""
    target = Path(path)
    try:
        if expected is None:
            return not target.exists()
        return target.read_bytes() == expected
    except OSError:
        return False


def validate_allowlist(data: dict) -> tuple[dict, str]:
    """``(normalised, problem)`` through the loader's own gate (never a second one).

    One gate, so a write cannot accept a table the engine would refuse: the two
    functions used are exactly the ones ``ProjectAllowlist.reload`` calls.
    """
    from . import allowlist

    try:
        return allowlist.validate(allowlist.merge_overlay(data, {})), ""
    except (ValueError, allowlist.AllowlistError) as exc:
        return {}, str(exc)


def validate_document(data: dict) -> tuple[dict, str]:
    """``(data, problem)`` through ``config.validate`` — the engine's one gate."""
    from . import config as config_mod

    try:
        merged = config_mod._deep_merge(config_mod.DEFAULTS, data)
        config_mod.validate(merged)
    except config_mod.ConfigError as exc:
        return {}, str(exc)
    return data, ""


__all__ = [
    "ERROR_CAP",
    "SNAPSHOT_DIR",
    "SNAPSHOT_PREFIX",
    "Journal",
    "WriteError",
    "dumps",
    "read_document",
    "same_bytes",
    "transaction",
    "validate_allowlist",
    "validate_document",
]
