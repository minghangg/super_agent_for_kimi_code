"""Reading one credential file: value, or the reason there is no usable one (#182).

Why this module exists
----------------------
Three rounds of QA on #182 turned on the same question, and it is a question about
**one file**, not about the resolution chain:

* r1: a file that cannot be decoded raised ``UnicodeDecodeError`` straight through
  the page (P0);
* r2: a file that could be read but carried no credential read as "not configured"
  and the project silently used the global token (P1).

Both were one collapse — "present but unusable" answered as "absent". The rule that
fixes it is small and has nothing to do with which layer wins, so it lives here:
:func:`probe` returns ``(value, problem)`` and only a **missing file** answers
``("", "")``.

Why a separate module: :mod:`super_agent.github.credential` owns the three-level
chain and the write side; adding four file-parsing branches pushed it past the
300-line target. This is the piece with its own subject and its own tests.

Nothing here reads a value into a response: the value goes to the caller's chain,
and every branch here is a sentence an operator can act on.
"""
from __future__ import annotations

from pathlib import Path

#: What a credential line looks like: ``<变量名>=<值>``. Parsed rather than
#: regexed because the value may contain ``=`` and the first split is the boundary.
SEPARATOR = "="

#: Lines starting with this are commentary, not credentials. A file of comments is
#: "present but empty" and gets its own sentence.
COMMENT_PREFIX = "#"

#: UTF-8 BOM, stripped before parsing. Notepad adds one, and a BOM makes the first
#: key read as ``\ufeffGITHUB_TOKEN`` — a file that looks right and matches nothing.
BOM = "\ufeff"


def probe(path, env_name: str) -> tuple[str, str]:
    """``(值, 问题)`` for one credential file: five outcomes, none of them silent.

    ``problem`` is empty in exactly two cases — a usable value, and a file that
    does not exist at all. The second is "not configured", which callers must keep
    distinct from "configured wrong" (``fail_loud.md`` §三).

    The four problem shapes each name what is wrong:

    * the path exists but is not a regular file (a directory, a broken link);
    * it cannot be opened (permissions) or decoded — **PowerShell 5.1's ``>``
      writes UTF-16LE by default**, and ``docs/auth.md`` tells people to create
      this file from a shell, so this is a shape that happens, not one invented;
    * it is empty, or holds only comments;
    * it is readable but names a **different** key, or names this key with an
      **empty value**.
    """
    target = Path(path)
    if not target.exists():
        return "", ""
    if not target.is_file():
        return "", f"{target.name} 存在但不是普通文件（目录或断链）：读不出凭据"
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return "", (f"{target.name} 读不出（{type(exc).__name__}: {exc}）；"
                    "凭据文件应是 UTF-8，PowerShell 5.1 的 `>` 默认写 UTF-16")
    return parse(raw, env_name, name=target.name)


def parse(raw: str, env_name: str, *, name: str = "") -> tuple[str, str]:
    """``(值, 问题)`` for one file's text. See :func:`probe` for the shapes.

    A parse rather than a scan: the earlier version looked for ``startswith(key)``
    and returned ``""`` otherwise, so every failure looked like "no file". Naming
    the failure is what lets the refusal text say **which** thing is wrong.
    """
    label = name or "凭据文件"
    lines = [line.strip() for line in raw.lstrip(BOM).splitlines()]
    if not lines:
        return "", f"{label} 是空的：没有任何一行；它存在但没有凭据，删掉它就回落到全局"
    content = [line for line in lines
               if line and not line.startswith(COMMENT_PREFIX)]
    if not content:
        return "", (f"{label} 里只有注释，没有 {env_name}= 那一行；"
                    "它存在但没有凭据，删掉它就回落到全局")
    other_keys = []
    for line in content:
        key, _sep, value = line.partition(SEPARATOR)
        if key.strip() != env_name:
            other_keys.append(key.strip() or line)
            continue
        value = value.strip().strip('"').strip("'")
        if not value:
            return "", (f"{label} 里 {env_name}= 的值为空；"
                        "清空请删掉文件，不要留一个空值（空值不等于未配置）")
        return value, ""
    shown = "、".join(other_keys[:3]) + ("…" if len(other_keys) > 3 else "")
    return "", (f"{label} 里没有 {env_name}= 这一行"
                f"（现有键：{shown or '无'}）：这把钥匙不会被读到")


__all__ = ["BOM", "COMMENT_PREFIX", "SEPARATOR", "parse", "probe"]
