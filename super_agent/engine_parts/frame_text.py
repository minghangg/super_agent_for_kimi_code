"""The one line a person reads for each kind of frame.

Extracted from ``engine.py`` (4735 lines before this move) rather than added to
it: a large file may be edited, but a change may not make it longer. These four
builders are pure - text in, text out - so they move without dragging state.

The wording is not decoration. ``release_text`` is what the supervisor reads
when a release is announced, ``qa_notice_text`` names the project and the cid a
project PM must answer, ``pm_frame_text`` is the PM verdict frame, and
``at_frame_text`` is the line the AT flow's frame carries. Each is asserted by
tests through the engine's call sites, and keeping them in one module is what
makes "did we change what a person reads?" a question with one file as the
answer.
"""
from __future__ import annotations


def release_text(issue, cid) -> str:
    """The issue and the verdict that closed it."""
    return f"【可关单】#{int(issue)}，QA cid {cid}（P0=0，无必修项）"


def supervisor_signal_text(issue, cid, kind: str, who: str = "") -> str:
    """The line a PM reads when the supervisor's own action comes back (#165).

    A ``退回`` means the work returned and the PM must re-dispatch; a ``收口``
    means the thread is closed. Both used to reach nobody: the envelope judged
    the title "unknown", so no frame was ever built.

    ``who`` is the supervisor's own key when it is readable. It is *not* the
    recipient - the frame goes **to** the PM - it is what tells a PM which
    supervisor sent it back.

    The caller must pass the key the author **proved** (``verified_sender``'s
    answer, ``supervisor_signal``), never the title's ``who`` segment: the title
    is text anyone can type, so signing with it labels the frame with a name its
    author chose rather than the one they were verified under (round 5, QA cid
    7297123307).
    """
    word = {"supervisor_reject": "退回", "supervisor_close": "收口"}.get(
        str(kind or ""), str(kind or ""))
    origin = f"（{who}）" if who else ""
    return f"【主管{word}】#{int(issue)}，cid {cid}，请 PM 处理{origin}"


def rotation_text(issue, cid, action: str, who: str = "") -> str:
    """The line a rotation handoff carries (#174).

    ``rotation.md`` §6.1 step 4 promises a frame per rotation comment, and
    before #174 all three actions produced none: the supervisor learned about a
    finished handoff from the user.

    ``who`` is the key the author **proved** (a session key resolved to a live
    session), never the title's text - the title is typed by hand, so it names
    a claim, not an identity.
    """
    origin = f"（{who}）" if who else ""
    word = str(action or "交接")
    return f"【{word}】#{int(issue)}，cid {int(cid)}，请接手{origin}"


def qa_notice_text(project, issue, cid, verdict, round_no: int = 0) -> str:
    """One QA verdict, addressed to the project PM.

    ``round_no`` is **how many QA verdicts this assignment has recorded** by the
    time this one is applied (1 = first QA). It is in the line because the PM's
    next move depends on it: from the second reject onwards the PM stops
    dispatching and asks the supervisor to arbitrate (#169). Omitted (``0``)
    means "this verdict was not applied by a round that could count it" - the
    retry path re-sends a stored payload and must not invent a number.
    """
    line = f"【QA 结论】{project}#{int(issue)} {verdict}，QA cid {cid}"
    if round_no > 0:
        line += f"（第 {int(round_no)} 次 QA）"
    return line


def pm_frame_text(issue, cid, verdict: dict, *, exception: bool) -> str:
    """The one line a person reads for a PM frame.

    ``escalation_only`` is the third case, and calling it "unreadable" was
    actively wrong: the comment declared no state on purpose, because it asks
    for a decision rather than reporting one. The engine read a supervisor's
    own ``[告警]`` back as "the PM's answer could not be read" and filed a row
    nobody could resolve (#140 cid 7222965791 / 7223070715).
    """
    if verdict.get("escalation_only"):
        who = str(((verdict.get("five") or {}).get("who")) or "?")
        return f"【例外】#{int(issue)} 请求裁决（{who}，cid {cid}）"
    state = str(verdict.get("state") or "") or "unreadable"
    if exception:
        return (f"【PM 例外】#{int(issue)} PM 结论 {state}"
                f"（cid {cid}），需要人看一眼")
    return (f"【可关单】#{int(issue)}，PM 结论 ready"
            f"（cid {cid}），可以关单")


def at_frame_text(issue, cid, verdict: dict, *, exception: bool, kind: str,
                  question_url: str = "") -> str:
    """The one line an AT frame carries: a question, an exception, or a go."""
    state = str(verdict.get("state") or "") or "unreadable"
    if kind == "at_question":
        return (f"【AT 有疑问】#{int(issue)}（cid {cid}），请回答："
                f"{question_url or '（问卷链接未生成，见事件日志）'}")
    if exception:
        return (f"【AT 例外】#{int(issue)} AT 结论 {state}"
                f"（cid {cid}），需要人看一眼")
    return f"【AT 可派单】#{int(issue)}（cid {cid}），可以派单"

def parse_ts(value: str):
    """Parse an ISO timestamp; ``None`` when unusable.

    One copy, three former callers (``engine._parse_ts``, ``watchdog._parse``,
    ``doctor._parse``). Each carried the same four branches and the same
    ``Z`` handling bug: ``fromisoformat`` before 3.11 rejects ``Z``, so the
    copies that did not translate it answered ``None`` for a perfectly good
    timestamp - a silent "unusable" that reads like a data problem.
    """
    from datetime import datetime

    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
