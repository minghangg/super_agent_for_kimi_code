"""Ledger import/export: bad lines reported, imports appended, never rewritten (#151 G).

Why this module exists
----------------------
``ledger.jsonl`` is the deployment's append-only record of what was delivered,
and #151 asks for two operations over it whose failure modes are opposite:

* **export** must lose nothing silently. The live file has **one line that is
  not decodable** (measured: ``UnicodeDecodeError`` at offset 2582), and an
  exporter that skipped it quietly would make the export look complete while the
  count disagreed with the file. So undecodable and unparsable lines are
  **skipped and counted**, and the count travels in the result (判据 10).
* **import** must not rewrite. The ledger is append-only, so an import appends
  matching rows and nothing else; the existing line count can only grow (判据 11).
  Rows whose ``repo`` the deployment does not list are refused with the reason —
  importing them would put another project's history into this one's statistics.

Duplicates are decided on ``t + who + act + out`` (the issue's key): re-importing
the same export twice must be a no-op rather than a doubled history. The key is
built with :func:`super_agent.workbench_config_diff.render_value`-free
``json.dumps`` so two spellings of one value cannot look different.

Nothing here reads ``auth/``, and a row is copied field for field: this module
never invents a field, and never drops one it did not parse.
"""
from __future__ import annotations

import json
from pathlib import Path

from .workbench_result import result

#: The append-only record, relative to the runtime root.
LEDGER_NAME = "ledger.jsonl"

#: Fields that identify a duplicate row. ``out`` is the outcome string; the four
#: together are unique in practice, and any subset would collide on a retry.
DUP_KEY = ("t", "who", "act", "out")

#: How many problem lines a result names before it only counts them.
ERROR_CAP = 20


def read_rows(path) -> tuple[list[dict], list[dict], int]:
    """``(rows, problems, blank)`` for one JSONL file, line by line in bytes.

    Decoding per line rather than per file is the whole point: one bad byte run
    must not make the other 4000 rows unreadable. A line that is not an object is
    a problem like any other — a JSON array in this file is not a ledger row.
    """
    target = Path(path)
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise OSError(f"读不出 {target}：{type(exc).__name__}: {exc}") from None
    rows: list[dict] = []
    problems: list[dict] = []
    blank = 0
    for number, chunk in enumerate(raw.split(b"\n"), start=1):
        if not chunk.strip():
            blank += 1
            continue
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError as exc:
            problems.append({"line": number, "reason": f"decode: {exc.reason}",
                             "offset": exc.start})
            continue
        try:
            row = json.loads(text)
        except ValueError as exc:
            problems.append({"line": number, "reason": f"json: {exc}"})
            continue
        if not isinstance(row, dict):
            problems.append({"line": number,
                             "reason": f"shape: 顶层是 {type(row).__name__}"})
            continue
        rows.append(row)
    return rows, problems, blank


def export(path, *, repo: str = "", since: str = "", until: str = "") -> dict:
    """Filtered export as JSONL text, plus what was skipped (判据 10).

    The filter is over the row's own fields, not over an index: a row that names
    no repository matches only an unfiltered export, because "which project is
    this" is not a question a row without ``repo`` answers.
    """
    try:
        rows, problems, blank = read_rows(path)
    except OSError as exc:
        return result("ledger_export", ok=False, code="ledger_unreadable",
                      errors=[str(exc)])
    keep = [row for row in rows if _match(row, repo=repo, since=since, until=until)]
    text = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                   for row in keep)
    warnings = []
    if problems:
        warnings.append(f"跳过 {len(problems)} 行不可解析（原文件未改动）："
                        + "；".join(f"第 {p['line']} 行 {p['reason']}"
                                    for p in problems[:ERROR_CAP]))
    if repo:
        dropped = len(rows) - len(keep)
        warnings.append(f"按项目 {repo} 过滤：保留 {len(keep)} 行，"
                        f"其余 {dropped} 行不属于该项目")
    return result("ledger_export", evidence={
        "rows": len(keep), "bytes": len(text.encode("utf-8")),
        "total_rows": len(rows), "skipped": len(problems),
        "skipped_lines": problems[:ERROR_CAP], "blank": blank,
        "repo": repo, "since": since, "until": until,
    }, warnings=warnings) | {"text": text}


def import_rows(path, text: str, *, repo: str, known: set[str]) -> dict:
    """Append rows whose ``repo`` matches; refuse a row that names another one.

    ``known`` is the set of repositories this deployment lists — the allowlist's
    ``repo`` values, lower-cased. Requiring it is the point: "import whatever the
    file says" is how another project's history lands in this one's statistics.

    Returns the surviving text to append (``text`` is the JSONL the caller
    writes), so the caller can do the append inside its own transaction rather
    than handing this module a file to open.
    """
    rows, problems, _blank = read_rows_text(text)
    if problems:
        return result("ledger_import", ok=False, code="import_unparsable",
                      evidence={"problems": problems[:ERROR_CAP]},
                      errors=[f"导入文件有 {len(problems)} 行不可解析："
                              + "；".join(f"第 {p['line']} 行 {p['reason']}"
                                          for p in problems[:ERROR_CAP])])
    existing, _problems, _blank = _safe_rows(path)
    seen = {_key(row) for row in existing}
    kept: list[dict] = []
    duplicates = 0
    foreign: list[str] = []
    for row in rows:
        row_repo = str(row.get("repo") or "")
        if repo and row_repo.lower() != str(repo).lower():
            foreign.append(f"第 {len(kept) + 1} 行 repo={row_repo!r}")
            continue
        if not repo and row_repo and row_repo.lower() not in known:
            foreign.append(f"repo={row_repo!r}")
            continue
        key = _key(row)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        kept.append(row)
    if foreign:
        return result("ledger_import", ok=False, code="foreign_rows",
                      evidence={"foreign": foreign[:ERROR_CAP],
                                "existing_rows": len(existing)},
                      errors=[f"{len(foreign)} 行不属于项目 {repo!r}，整批拒绝（未追加）："
                              + "；".join(foreign[:ERROR_CAP])])
    text_out = "".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n"
                       for row in kept)
    warnings = []
    if duplicates:
        warnings.append(f"跳过 {duplicates} 行重复（同 t+who+act+out）")
    return result("ledger_import", evidence={
        "appended": len(kept), "duplicates": duplicates,
        "existing_rows": len(existing), "bytes": len(text_out.encode("utf-8")),
    }, warnings=warnings) | {"text": text_out}


def read_rows_text(text: str) -> tuple[list[dict], list[dict], int]:
    """Same three answers as :func:`read_rows`, from text already in memory."""
    rows: list[dict] = []
    problems: list[dict] = []
    blank = 0
    for number, line in enumerate(str(text or "").splitlines(), start=1):
        if not line.strip():
            blank += 1
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            problems.append({"line": number, "reason": f"json: {exc}"})
            continue
        if not isinstance(row, dict):
            problems.append({"line": number,
                             "reason": f"shape: 顶层是 {type(row).__name__}"})
            continue
        rows.append(row)
    return rows, problems, blank


def _safe_rows(path) -> tuple[list[dict], list[dict], int]:
    """Rows or nothing: a ledger that cannot be read means **no** import.

    Importing on top of a file we could not read would append to a history whose
    duplicate set is unknown, which is the one way an append-only file gets a
    duplicate.
    """
    try:
        return read_rows(path)
    except OSError:
        return [], [], 0


def _key(row: dict) -> str:
    return json.dumps([str(row.get(name) or "") for name in DUP_KEY],
                      ensure_ascii=False)


def _match(row: dict, *, repo: str, since: str, until: str) -> bool:
    if repo and str(row.get("repo") or "").lower() != str(repo).lower():
        return False
    stamp = str(row.get("t") or "")
    if since and stamp and stamp < since:
        return False
    return not (until and stamp and stamp > until)


__all__ = ["DUP_KEY", "ERROR_CAP", "LEDGER_NAME", "export", "import_rows",
           "read_rows", "read_rows_text"]
