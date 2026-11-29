"""Text checks for a delivery comment: fields, counter-examples, scope.

Split from :mod:`delivery_core` when the combined module crossed the 300 logic
line target -- the tool that enforces the target has to obey it.

What these three share: they read **the delivery's own words** rather than the
AST. That is why they can only warn about content (a field may be present under
another heading) while a cited script that does not exist is a hard block.

Nothing here decides correctness. See ``delivery_core``'s docstring for the full
list of what the static half cannot see.
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from delivery_core import (
    CE_SCRIPT_MAX_AGE_S,
    CE_SCRIPT_PATTERN,
    REQUIRED_FIELDS,
    Report,
    _rel,
)


def check_comment_fields(comment: str, report: Report) -> None:
    """The delivery comment should carry the seven fields ``worker.md`` §4 lists.

    Loose matching on purpose -- see :data:`REQUIRED_FIELDS`. A miss is a
    ``warn``: the reviewer decides whether the content is there under another
    heading.
    """
    for name, pattern in REQUIRED_FIELDS.items():
        if not re.search(pattern, comment, re.IGNORECASE):
            report.add("warn", f"missing_field:{name}",
                       f"交付评论里找不到「{name}」",
                       fix="补上，或说明为何本单不需要")


def check_counterexample_evidence(comment: str, report: Report) -> None:
    """A counter-example the delivery names must exist, and be fresh.

    ``block`` when the path does not exist -- a delivery that cites a script it
    never wrote is a false claim. ``warn`` when it is stale.

    Cannot see: whether the script's *output* supports the claim. That is the
    #146 gap, and only a re-run answers it; this check closes the "never ran it
    at all" half.
    """
    cited = CE_SCRIPT_PATTERN.findall(comment)
    if not cited:
        report.add("warn", "no_ce_script",
                   "交付里没有反例脚本路径",
                   fix="写 `D:/temp_safkc/<名字>.py`，便于复核")
        return
    for raw in cited:
        path = Path(raw)
        if not path.is_file():
            report.add("block", "ce_script_missing",
                       "交付引用的反例脚本不存在", path=raw,
                       fix="补上脚本，或删掉这条引用")
            continue
        age = time.time() - path.stat().st_mtime
        if age > CE_SCRIPT_MAX_AGE_S:
            report.add("warn", "ce_script_stale",
                       f"反例脚本 {age / 60:.0f} 分钟没更新，可能没重跑",
                       path=raw, fix="重跑并贴输出")


def check_scope(issue_body: str, changed: list[Path], report: Report) -> None:
    """Files the Issue says "do not change" must not appear in the diff.

    Only the fixed phrasing counts (``不改 `x``` / ``不许改 `x```); a body that
    forbids in prose is invisible here, which is why this is a convenience, not
    a gate. The patterns are matched against the changed paths' suffixes/names.
    """
    if not issue_body:
        return
    forbidden = set()
    for match in re.finditer(r"(?:不改|不许改|禁止改)\s*`([^`]+)`", issue_body):
        forbidden.add(match.group(1).strip())
    if not forbidden:
        return
    for path in changed:
        rel = _rel(path)
        for token in forbidden:
            if token.endswith("*"):
                if rel.startswith(token.rstrip("*")):
                    report.add("block", "forbidden_file_touched",
                               f"Issue 边界写「不改 {token}」", path=rel,
                               fix="回退该文件；确需改则在 Issue 说明")
            elif rel == token or path.name == token:
                report.add("block", "forbidden_file_touched",
                           f"Issue 边界写「不改 {token}」", path=rel,
                           fix="回退该文件；确需改则在 Issue 说明")
