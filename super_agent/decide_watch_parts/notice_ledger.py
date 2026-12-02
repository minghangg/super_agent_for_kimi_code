"""The notice ledger's files: one append-only row per event, plus a last-state file.

Why a module of its own (#190 QA P0-2): the ledger half is a small, closed book -
path resolution, append, fold-on-read, and an atomically replaced summary file -
and it shares no logic with the delivery decision. Keeping both in one module put
the moved block over the 300-line target, and the two halves have different
readers: the delivery leg writes rows, while ``/healthz`` and a person read the
summary.

Two properties are load-bearing and were the reason the original code was careful:

* rows are **append-only**, and "the newest row for a fingerprint wins" is applied
  when **reading** - so a retry never rewrites history and a crash mid-write loses
  at most one row;
* the summary is written through a **pid-local temp file plus ``os.replace``**, so
  a reader never sees half a JSON document.

A write failure is logged rather than raised: the delivery outcome is already
known at that point, and failing the round would lose the fact that it was
delivered. The caller keeps the verdict either way.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

_HOST = None


def bind(host) -> None:
    """Install the host module whose names this one borrows. Idempotent."""
    global _HOST
    _HOST = host


def _host_attr(name: str):
    if _HOST is None:
        raise RuntimeError(f"decide_watch_parts.notice_ledger: 未 bind 宿主，拒绝猜 {name}")
    return getattr(_HOST, name)


def log(msg: str) -> None:
    return _host_attr("log")(msg)


def ledger_path() -> Path:
    return _host_attr("_path")("supervisor_notice_ledger_path",
                               "supervisor_notice_ledger.jsonl")


def last_path() -> Path:
    return _host_attr("_path")("supervisor_notice_last_path",
                               "supervisor_notice_last.json")


def rows() -> dict:
    """台账**最新态**：同一指纹后写的行覆盖先写的行（追加式，只读时折叠）。"""
    out: dict = {}
    try:
        text = ledger_path().read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("fp"):
            out[str(row["fp"])] = row
    return out


def append(row: dict) -> None:
    try:
        p = ledger_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError as exc:
        log(f"[supervisor-notice] 台账写盘失败：{exc}")


def last_read(keys) -> dict:
    try:
        d = json.loads(last_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def last_write(keys, **fields) -> None:
    st = last_read(keys)
    for key in keys:
        st.setdefault(key, None)
    st.update(fields)
    st["updated"] = datetime.now().isoformat(timespec="seconds")
    try:
        p = last_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f"{p.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, p)
    except OSError as exc:
        log(f"[supervisor-notice] last.json 写盘失败：{exc}")
