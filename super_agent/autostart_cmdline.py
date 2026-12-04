"""Command-line and path parsing for the ISS-101 consistency check (#204).

Why this moved out of :mod:`super_agent.autostart`
--------------------------------------------------
``autostart`` is the file that decides *what to install* and how to read it
back; the parsing below answers a different question -- "which file does this
command line name". Separating them is what lets the parsers be tested without
the PowerShell surface, and it is how the over-line file pays for the two new
backends instead of growing (``worker.md`` §3.1.1).

Nothing here touches the filesystem or a subprocess except
:func:`parse_script`, which reads one text file.

The comparison unit is the **absolute .py path token** in a command line, never
the basename: a basename is identical wherever the file lives, so it cannot tell
one checkout from another. The quoted form is the only reliable shape when the
path contains a space (``D:\\Program Files\\...``); the unquoted form covers what
``Get-CimInstance`` prints for a path without one.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

_QUOTED_PY = re.compile(r'"([A-Za-z]:[\\/][^"]*?\.py)"')
_UNQUOTED_PY = re.compile(r'(?<!")[A-Za-z]:[\\/][^"\s]*?\.py')
_START_PROCESS = re.compile(r'^\s*Start-Process\b', re.IGNORECASE)
_ROOT_ASSIGN = re.compile(r'^\s*\$root\s*=\s*(.+?)\s*$', re.IGNORECASE)
_QUOTED_LITERAL = re.compile(r"""["']([^"']*\.py)["']""")

#: The two parts a login start is made of. Neutral names: the task each maps to
#: is a deployment fact and lives in ``agent_config`` (``autostart.tasks``).
PARTS = ("wss_bus", "decide_watch")


def normalize(path: str) -> str:
    """Case-folded, symlink-resolved form -- what "same file" means here."""
    return os.path.normcase(os.path.realpath(str(path)))


def token_paths(command_line: str) -> list[str]:
    """Every absolute ``.py`` path token in a command line, in order.

    Two shapes merged: quoted (the only reliable form when the path contains a
    space) and bare. Tokens come back as written -- no anchor is added, because
    a token already carries one.
    """
    text = command_line or ""
    found: list[str] = []
    for match in _QUOTED_PY.finditer(text):
        found.append(match.group(1))
    for match in _UNQUOTED_PY.finditer(text):
        token = match.group(0)
        if token not in found:
            found.append(token)
    return found


def single_token(command_line: str) -> tuple[str, str]:
    """``(path, "")`` when exactly one token, else ``("", reason)``.

    "Not exactly one" is an answer, not a gap to fill with the first hit:
    taking the first makes the verdict depend on how the line happens to be
    ordered.
    """
    tokens = token_paths(command_line)
    if not tokens:
        return "", "命令行里没有绝对 .py 路径"
    if len(tokens) >= 2:
        return "", f"命令行里有 {len(tokens)} 个绝对 .py 路径，多半目标，无法判定"
    return tokens[0], ""


def root_hops(text: str) -> tuple[int, str]:
    """How many levels ``$root`` climbs from ``$PSScriptRoot``.

    Only the shipped shape is understood -- ``$root = Resolve-Path (Join-Path
    $PSScriptRoot '..\\..')``. Guessing a rewrite for any other expression is
    how a parser starts inventing paths.
    """
    hops = -1
    for line in text.splitlines():
        match = _ROOT_ASSIGN.match(line)
        if not match:
            continue
        rhs = match.group(1)
        if "$PSScriptRoot" not in rhs:
            return 0, "$root 不是由 $PSScriptRoot 推导的"
        hops = rhs.count("..")
    if hops < 0:
        return 0, "脚本里没有 $root 赋值"
    return hops, ""


def parse_script(path: Path) -> tuple[dict, str]:
    """``({part: (target, script)}, reason)``; reason is "" when it parsed.

    Parsing, not rewriting: a ``Start-Process`` line either names a literal
    ``.py`` or a ``$root\\...`` path whose root the script itself derives. Any
    other shape is reported unparsable instead of guessed at, and a script with
    no ``Start-Process`` at all is an error -- silently skipping it is how the
    check would pass on a script that starts nothing.
    """
    if not path.is_file():
        return {}, f"脚本不存在：{path}"
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        return {}, f"脚本读不出：{path}（{type(exc).__name__}）"

    # "No start line" is checked before the root derivation: a script that
    # starts nothing has no root worth resolving, and reporting the missing
    # root first would name the symptom instead of the fault.
    lines = [ln for ln in text.splitlines() if _START_PROCESS.match(ln)]
    if not lines:
        return {}, f"脚本内找不到启动行（{path}）"

    hops, why = root_hops(text)
    if why:
        return {}, f"脚本内无法解析 $root：{why}（{path}）"
    root = path.parent
    for _ in range(hops):
        root = root.parent

    out: dict = {}
    for line in lines:
        literals = [raw.strip() for raw in _QUOTED_LITERAL.findall(line)]
        literals = [raw for raw in literals if raw.lower().endswith(".py")]
        if not literals:
            return {}, f"脚本内无法解析启动行：{line.strip()[:90]}（{path}）"
        targets: list[str] = []
        for raw in literals:
            if "$root" in raw:
                tail = raw.split("$root", 1)[1].lstrip("\\/").replace("\\", "/")
                targets.append(str(root / tail))
            elif re.match(r"^[A-Za-z]:[\\/]", raw):
                targets.append(raw)
            else:
                return {}, f"脚本内无法解析启动行：{line.strip()[:90]}（{path}）"
        if len(targets) >= 2:
            return {}, (f"启动行里有 {len(targets)} 个 .py，多半目标，无法判定："
                        f"{line.strip()[:90]}（{path}）")
        target = targets[0]
        stem = Path(target).stem.lower()
        for part in PARTS:
            # `<part>.py` is the direct form; `<part>_<suffix>.py` is the shim
            # form (ISS-102: `wss_bus_safkc.py`). Both name the same part --
            # refusing the second shape made the check report "no start line"
            # for a script that does start the bus.
            if stem == part or stem.startswith(f"{part}_"):
                out[part] = (normalize(target), str(path))
    return out, ""


def shorten(path: str, root: Path | None) -> str:
    """``<rootname>/<rel>`` inside the root; the full path otherwise.

    Display only: the comparison already ran on the normalized form, so the
    original casing comes from the token, not from a second resolution.
    """
    rel = None
    if root:
        try:
            candidate = Path(path)
            base = Path(os.path.realpath(str(root)))
            real = Path(os.path.realpath(str(candidate)))
            if os.path.normcase(str(base)) == os.path.normcase(str(real)):
                rel = None
            elif os.path.normcase(str(real)).startswith(
                    os.path.normcase(str(base)) + os.sep):
                rel = str(real)[len(str(base)) + 1:].replace("\\", "/")
        except OSError:
            rel = None
    if rel is None:
        return path
    return f"{root.name}/{rel}"
