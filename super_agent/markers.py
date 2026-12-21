"""Delivery and review markers, read from the **first non-empty line** only.

``gh_issue.py comment`` prefixes every worker comment with
``[WK:<worker-name>] `` and every QA comment with ``[QA] ``. Those prefixes are
how the engine recognises a delivery and a review, so parsing has to be precise
in two ways:

* **only the first non-empty line is a marker.** A comment that *quotes* a
  delivery (``see [WK:foo] above``) is discussion, not a delivery; scanning the
  whole body would turn every quotation into a second delivery.
* the name is the worker's session key, so it is compared verbatim (after
  stripping). A marker that does not match a live worker falls back to "the
  only live worker on this thread" in the caller, never to a guess.

Legacy behaviour is unchanged: a comment without a marker is handed back to the
keyword triage exactly as before.

**The QA verdict is not a substring test.** ``"通过" in "不通过"`` is true, so a
table ordered "check PASS first" turns every rejection into a pass - which is
exactly what real corpora do (7 of 10 sampled rejections were flipped that way).
:func:`parse_review` therefore compares **positions**, not table order: the
earliest hit wins, and at the same position the longest word wins.

**``fix_needed`` is not read from prose.** Four revisions tried to decide "does
this review still ask for work" from the wording of the first line: requirement
words, negation tables, count relations, an "all of it is done" phrase. Each
layer closed the shape it was written for and opened another, because the
question is "which batch does this clause talk about" - a parse, not a
substring. The answer is now a **structured marker** the QA writes on purpose::

    [QA] 通过   <!-- fix_needed: false -->
    [QA] 有条件通过（1 条 P1 必须修）  <!-- fix_needed: true -->

and the default is the safe side: **no readable marker means "there is work
left"**, so nothing is announced. A missed announcement leaves a person a row
to look at; a false one tells the reader a release is ready while it is not,
and nothing downstream can notice.
"""
from __future__ import annotations

import re
import unicodedata

from . import issuekey
from . import sessionkeys

# A delivery is ``[<role>:<name>]`` on the first line, name 1..64 non-]
# characters. The role set is closed on purpose: ``PM`` and ``QA`` are
# **excluded** because they already own first-line prefixes of their own
# (``[PM:TASK]`` dispatch, ``[PM]`` verdict, ``[QA]`` review) and the delivery
# test runs before all of them - admitting ``PM`` would read every task book as
# a delivery named ``TASK`` (#ISS-91, ``triage.engine_triage``).
DELIVERY_PREFIXES = ("WK", "SC", "ST", "AU", "RV", "AT", "PL")
DELIVERY_RE = re.compile(
    r"^\s*\[(" + "|".join(DELIVERY_PREFIXES) + r"):([^\]\n]{1,64})\]", re.I)

# Kept because the name is public, but it is **no longer what
# :func:`parse_delivery` uses**: ``[WK:x]`` is one member of ``DELIVERY_RE``.
# Deprecated: new code must go through ``DELIVERY_RE``/``parse_delivery``.
WK_RE = re.compile(r"^\s*\[WK:([^\]\n]{1,64})\]", re.I)

# ``[QA]`` in either bracket width. ``gh_issue.py`` writes the ASCII form;
# hand-written comments use the full-width one, and real corpora contain both
# doubled (``[QA] [QA] ...``) because two tools prefix the same comment.
QA = "QA"
QA_PREFIX_RE = re.compile(r"^\s*[\[［]\s*QA\s*[\]］]\s*", re.I)

# A verdict is only read inside this clause when the line has one: a body that
# starts with the conclusion and then quotes the judging rules must not have
# the quote judged instead.
CLAUSE_RE = re.compile(r"(?:结论|判定)\s*[:：]")

# Unlike a substring table, order here carries no precedence: the verdict is
# decided by position (see :func:`_first_hit`).
PASS_WORDS = ("有条件通过", "通过", "pass")
REJECT_WORDS = ("不通过", "未通过", "退回", "reject")
WORD_TABLE = tuple([(w, "pass") for w in PASS_WORDS]
                   + [(w, "reject") for w in REJECT_WORDS])

# A hit followed by one of these is not a verdict: ``通过项先说`` and
# ``参与者`` are ordinary prose, not conclusions.
TAILS = ("项", "者")

# ------------------------------------------------------------- fix_needed bit
#
# The whole mechanism is this pair of patterns. It is deliberately narrow: an
# ASCII key, one colon, one of two ASCII words, **wrapped in an HTML comment**
# and **at the end of the line**.
#
# Both extra conditions exist to separate a *statement* from a *mention*:
#
# * ``<!-- -->`` is invisible in rendered Markdown, so nobody writes it inside
#   an ordinary sentence. A bare ``fix_needed: false`` in running prose is a
#   sentence *about* the marker, not a marker.
# * anchoring at ``$`` excludes the shapes a review about this very protocol
#   produces: "上轮记录是 <!-- fix_needed: false -->，本轮仍须修" and
#   "本轮通过。QA 应写 fix_needed: false 表示无必修项，但本单有 1 条 P1 必须修".
#   In both, the token is a quotation or an instruction, and the clause's own
#   conclusion says the opposite.
#
# Two tokens that disagree still answer the safe side. ``FIX_TOKEN_ANY_RE`` is
# the un-anchored form, used only to notice a second token; it never decides on
# its own.
#
# **The protocol, stated once:**
#
# 1. a wrapped token at the end of the line **is** this review's declaration;
#    nothing else on the line can override it (see ``read_fix_token``).
# 2. if you mean to *quote* someone else's token, **do not leave it at the end
#    of the line** - put it mid-sentence, where it reads as a mention. The
#    parser cannot tell "I quote" from "I declare"; only the position can.
# 3. any wrapped token **anywhere** in the line that disagrees with the tail
#    makes the answer fall back to the safe side (no announcement). That is
#    deliberate: a line containing two conflicting declarations has not said
#    one thing, and announcing a release off it is the failure this bit exists
#    to stop. It costs a missed notice, never a false one.
_TOKEN = r"fix_needed\s*:\s*(true|false)"
FIX_TOKEN_RE = re.compile(r"<!--\s*" + _TOKEN + r"\s*-->\s*$", re.I)
FIX_TOKEN_ANY_RE = re.compile(r"<!--\s*" + _TOKEN + r"\s*-->", re.I)
FIX_TOKEN_CORE_RE = re.compile(_TOKEN, re.I)
TRUE, FALSE = "true", "false"


def first_line(body: str) -> str:
    """The first non-empty line of ``body`` (whitespace-trimmed)."""
    for line in str(body or "").splitlines():
        if line.strip():
            return line.strip()
    return ""


# ------------------------------------------------------------------ 五段式
# ISS-99: a first line that says who wrote it, what it did, who to tell, which
# project, and (optionally) which comment it answers:
#
#     [who]-[do]-[notify]-[project]
#     [who]-[do]-[notify]-[project]-[cid]
#
# Split on the **brackets**, never on "-": a session key and a project key both
# contain hyphens (`wk-ISS-98-dev-20261119`, `pm-<project>`), so `line.split("-")`
# shreds them. The regex matches segment by segment and lets the separator be
# whatever sits between two bracketed groups.
FIVE_RE = re.compile(
    r"^\s*\[([^\]\n]+)\]\s*-\s*\[([^\]\n]+)\]\s*-\s*\[([^\]\n]+)\]\s*"
    r"-\s*\[([^\]\n]+)\](?:\s*-\s*\[(\d+)\])?")

#: The twelve actions a five-part title may carry. Anything else is written to
#: GitHub and logged, but **never notifies** -- a wrong action word is a silent
#: non-notification, which is the safe direction. A false notification cannot be
#: taken back; a missing one leaves a row a person can see.
NOTIFY_ACTIONS = (
    "完工", "收口", "退回", "裁决", "告警", "派单", "接单",
    "交接要求", "交接完成", "交接就绪", "已归档", "调试",
)

#: Actions that are recorded but never notify anyone. `已归档` is a trail entry
#: (the work is done, nobody has an action), and `调试` exists so a probe does
#: not have to pretend to be a delivery.
SILENT_ACTIONS = frozenset({"已归档", "调试"})

#: Actions that spend no delivery quota. A superset of `SILENT_ACTIONS`:
#: `接单` notifies nobody either (user 2026-11-20: 「接单不通知，但是要改评论
#: 状态，发起者可以查询」), so it must stay out of the counter. Counting it
#: would let routine acknowledgements push real deliveries past the daily cap,
#: and there is nothing in an acknowledgement for a person to act on.
QUIET_ACTIONS = SILENT_ACTIONS | {"接单"}

NO_NOTIFY = "No Notify"


def _norm_notify(value: str) -> str:
    """``No Notify`` in any spelling -> one token. Everything else is kept."""
    return re.sub(r"\s+", "", str(value or "")).lower()


def parse_five(body: str) -> dict | None:
    """``{"who","do","notify","project","cid","line","action_ok"}`` or ``None``.

    ``None`` means "the first line is not a five-part title", which is a
    different answer from "a five-part title whose action is not recognised"
    (that one comes back with ``action_ok=False`` so the caller can log it).

    ``notify`` is returned as written. Whether it names a live session is the
    caller's question -- this module does not read the session table.
    """
    line = first_line(body)
    if not line:
        return None
    match = FIVE_RE.match(line)
    if not match:
        return None
    who, action, notify, project, cid = ((match.group(i) or "").strip()
                                         for i in (1, 2, 3, 4, 5))
    for value in (who, action, notify, project):
        if not value:
            return None
    return {
        "who": who,
        "do": action,
        "notify": notify,
        "project": project,
        "cid": cid,
        "line": line,
        "action_ok": action in NOTIFY_ACTIONS,
    }


def wants_notify(five: dict | None) -> bool:
    """Does this title ask anyone to be told? ``False`` when it says No Notify.

    ``接单`` never notifies whoever the ``notify`` segment names: acknowledging a
    job is a state change, not a request for attention (user 2026-11-20
    「接单不通知，但是要改评论状态，发起者可以查询」). The dispatcher looks the
    acknowledgement up by ``grep``/ledger; waking anyone for it just spends a
    turn to read "OK". Treating it as silent regardless of the segment also
    matches every row of the ISS-99 table, where the column is always
    ``No Notify`` -- a caller that wrote something else by mistake should not
    get a page out of it.
    """
    if not five or not five.get("action_ok"):
        return False
    if five["do"] in QUIET_ACTIONS:
        return False
    return _norm_notify(five["notify"]) != _norm_notify(NO_NOTIFY)


def is_session_key_name(name: str) -> bool:
    """Is ``name`` a session key (``wk-1``, ``scout-…``) rather than a bare role?

    A bare role word carries no name, so a delivery it claims matches no
    assignment (``assignment.unmatched`` on a comment that looked fine). Both
    the engine (``_five_leaf``) and the watcher
    (``decide_watch._is_real_delivery``) ask this question, and they must not
    answer it differently -- one refusing a line the other counts would let a
    comment be "not a delivery" for the engine and "spend quota" for the
    watcher.

    Two conditions, and the second is the one a prefix table cannot express:

    * a role prefix ``sessionkeys.role_of`` knows -- all eleven spellings, in
      both the short (``wk-``) and the long form (``scout-``, ``pm-``, ``qa-``).
      Checking ``DELIVERY_PREFIXES`` alone -- ``WK``, ``SC``, ``ST`` … -- read
      every long-lived assistant's session as "not a session key", so 84 of the
      147 recorded keys produced no delivery at all;
    * something **after** that prefix: ``[WK]`` is a role, ``[WK:wk-1]``'s name
      is a session. Without this a bare ``[WK]-[完工]-…`` becomes a delivery
      named ``WK``.
    """
    text = str(name or "").strip()
    role = sessionkeys.role_of(text)
    if not role:
        return False
    rest = text[len(role):].lstrip("-_ ")
    return bool(rest)


#: The roles whose session keys may carry a PM verdict. ``supervisor`` is here
#: because ``PM_PREFIX_RE`` already accepts ``[supervisor]`` -- the five-part
#: form must not admit a narrower set than the prefix it replaces.
VERDICT_KEY_PREFIXES = ("PM", "SUPERVISOR")


def _is_pm_or_supervisor_key(name: str) -> bool:
    """Is ``name`` a session key of a role allowed to declare a verdict?

    A five-part title's first segment is a **session key**, so the spelling is
    ``pm-<project>-<tail>``. Checking the prefix (rather than the whole name) is
    what keeps ``[wk-1]-[裁决]-…`` out: a worker that typed one word would
    otherwise release its own work, and the ``[PM]`` form it replaces never
    allowed that.
    """
    upper = str(name or "").strip().upper()
    return any(upper.startswith(prefix + "-") for prefix in VERDICT_KEY_PREFIXES)


#: Session-key prefixes whose owner may declare a QA review. `qa-` covers both
#: the standing QA (`qa-lwa-ISS-99`) and per-issue ones; `QA` alone is a role
#: marker and is rejected by :func:`is_session_key_name`.
QA_KEY_PREFIXES = ("QA",)


def _is_qa_key(name: str) -> bool:
    """Is ``name`` a QA session key?

    ``完工`` means "I finished my work" for every role, so a five-part title
    carrying it must be attributed before it can be read as a review verdict.
    Without this a worker passes its own work by typing one word -- the same
    hole the PM route closes with ``_is_pm_or_supervisor_key``, and one the
    ``[QA]`` prefix never had.
    """
    if not is_session_key_name(name):
        return False
    upper = str(name or "").strip().upper()
    return any(upper.startswith(prefix + "-") for prefix in QA_KEY_PREFIXES)


def _five_leaf(five: dict) -> tuple[str, str]:
    """``(marker, name)`` an old-style caller would have seen for this title.

    A delivery marker needs a name, and a five-part title's first segment is the
    session key -- exactly what ``[WK:<name>]`` carried. The action decides which
    of the old routes this maps to. QA ``完工`` is the exception: it is a review,
    never a delivery, so the engine's delivery-first triage cannot swallow it.

    ``who`` must start with a delivery prefix. ``[QB]-[完工]-…`` names a session
    that no role owns, so it yields ``("", "")`` and the caller treats it as
    "not a delivery" -- the same answer an unknown action gets. Accepting any
    first segment would let a typo create a delivery that matches no assignment.
    """
    who = five["who"]
    action = five["do"]
    if action not in ("完工", "调试"):
        return "", who
    if _is_qa_key(who):
        return "", ""
    if not is_session_key_name(who):
        return "", ""
    return who.upper().split("-", 1)[0], who


def parse_delivery(body: str) -> dict | None:
    """``{"marker", "name", "line"}`` when the body opens with a delivery marker.

    ``marker`` is the **prefix as written** (upper-cased: ``"WK"``, ``"SC"`` …),
    never a fixed value - a caller that reads it must not get ``"WK"`` for an
    ``[SC:…]`` line (#ISS-91).

    A five-part title (ISS-99) is checked first: its first segment is the session
    key, which is what the old marker carried as a name. Old-style
    ``[WK:<name>]`` lines still parse, so the 3,000+ comments already on GitHub
    keep their meaning.
    """
    line = first_line(body)
    if not line:
        return None
    five = parse_five(body)
    if five is not None:
        if five["do"] not in ("完工", "调试"):
            return None          # a verdict or a dispatch is not a delivery
        marker, name = _five_leaf(five)
        if not name:
            return None
        return {"marker": marker, "name": name, "line": line, "five": five}
    match = DELIVERY_RE.match(line)
    if not match:
        return None
    name = match.group(2).strip()
    if not name:
        return None
    return {"marker": match.group(1).upper(), "name": name, "line": line}


def has_marker(body: str) -> bool:
    return parse_delivery(body) is not None


def _strip_prefix(line: str, pattern: re.Pattern) -> str:
    """Drop every leading ``pattern`` match and normalise the rest to NFKC.

    NFKC makes the full-width brackets, colons and dashes of hand-written
    comments comparable with the ASCII ones ``gh_issue.py`` writes, so one word
    table covers both.
    """
    previous = None
    while previous != line:
        previous = line
        line = pattern.sub("", line, count=1).strip()
        line = unicodedata.normalize("NFKC", line)
    return line


def _strip_qa_prefix(line: str) -> str:
    """Drop every leading ``[QA]``/``［QA］`` from ``line``."""
    return _strip_prefix(line, QA_PREFIX_RE)


def _first_hit(text: str) -> tuple[str, str] | None:
    """``(verdict, word)`` for the earliest word, longest at that position.

    Positions are compared, never table order: ``不通过`` starts one character
    before the ``通过`` it contains, so it wins on position alone. ``有条件通过``
    and ``通过`` can start at the same index only if one contains the other, and
    there the longer word wins. A hit immediately followed by a tail
    (``通过项``/``通过者``) is skipped and the next occurrence is tried.
    """
    lower = text.lower()
    best: tuple[int, int, str, str] | None = None
    for word, verdict in WORD_TABLE:
        needle = word.lower()
        start = lower.find(needle)
        while start != -1:
            tail = lower[start + len(needle): start + len(needle) + 1]
            if tail and tail in TAILS:
                start = lower.find(needle, start + 1)
                continue
            candidate = (start, -len(needle), word, verdict)
            if best is None or candidate[:2] < best[:2]:
                best = candidate
            break
    if best is None:
        return None
    return best[3], best[2]


# --------------------------------------------------------------- session key
#
# The verdict markers say *what* was concluded; none of them says *who*
# concluded it. Every role shares one GitHub token, so the author login is the
# same for a real verdict and for a forgery. ``gh_issue.py comment --session-key``
# therefore appends one more wrapped token, on **its own line** (issue #87):
#
#     [PM] 可关单 #42 <!-- verdict: ready -->
#     <!-- session: pm-demo -->
#
# It has to be a separate line: every verdict token above is anchored at the end
# of its line, so appending ``<!-- session: ... -->`` to the same line hides the
# verdict from the parser - the trailing token would be the session token.
#
# **The last occurrence wins.** A body may quote another comment (and with it
# that comment's session token); the declaration is the one written last, and
# reading the first would let a quotation claim an identity.
SESSION_TOKEN_RE = re.compile(r"<!--\s*session\s*:\s*([A-Za-z0-9_.-]+)\s*-->",
                              re.I)


def read_session_token(text: str) -> str:
    """The session key named by a ``<!-- session: ... -->`` marker, or ``""``.

    Scans the **whole body**, not the first line: the token is appended as the
    last line on purpose (see above). No token answers ``""`` rather than a
    guess - the caller treats an empty key as "no attribution", which is the
    fail-closed side.

    Only the **last** marker counts. A body that quotes another comment carries
    that comment's token too, and the declaration is the one written last.
    """
    found = SESSION_TOKEN_RE.findall(str(text or ""))
    return found[-1] if found else ""


def read_fix_token(text: str) -> tuple[bool, str, bool]:
    """``(fix_needed, matched, structured)`` from the structured marker.

    Only a **comment-wrapped token at the end of the line** is a statement. A
    token quoted or described earlier in the line is prose about the marker:
    ``上轮记录是 <!-- fix_needed: false -->，本轮仍须修`` and
    ``QA 应写 fix_needed: false 表示无必修项，但本单有 1 条 P1 必须修`` both
    carry the token and both conclude the opposite. Anchoring it at the line's
    end is what tells the two apart without reading the sentence.

    Three answers, and the default is the third:

    * one trailing marker, and no other wrapped marker disagreeing with it -
      that value, ``structured``. **A trailing marker outvotes the prose**: it
      is the QA's deliberate declaration, the sentence is the description (see
      :func:`parse_review`);
    * wrapped markers that disagree - ``True`` (the safe side) and **not**
      structured. The line does not say one thing, and announcing a release off
      a self-contradicting line is the failure this bit exists to stop;
    * no trailing marker - ``True`` and not structured.

    ``matched`` is the marker as written (``<!-- fix_needed: false -->``), for
    the event log; it is empty whenever the answer did not come from a readable
    marker.
    """
    wrapped = [m.group(1).lower() for m in FIX_TOKEN_ANY_RE.finditer(text or "")]
    tail = FIX_TOKEN_RE.search(text or "")
    if tail is None:
        return True, "", False
    if len(set(wrapped)) > 1:
        return True, "", False
    core = FIX_TOKEN_CORE_RE.search(tail.group(0))
    return tail.group(1).lower() == TRUE, core.group(0), True


# ---------------------------------------------------------------- pm verdict
#
# A ``[PM]`` first line is the third marker. It carries a three-state verdict,
# and the states are **not** equally safe:
#
# * ``working`` - the work is in hand, so nobody is woken;
# * ``blocked`` - an exception frame goes to the supervisor;
# * ``ready``   - the release frame goes to the supervisor.
#
# Announcing a release is the only answer that costs someone real work if it is
# wrong, so it is the only answer that demands a **structured declaration** -
# the contract form ``<!-- verdict: ready|blocked|working -->`` (issue #57 §二),
# and the older ``<!-- ready: true|false -->`` still honoured for comments
# written before it. Prose alone can say "working" or "blocked" (both are safe:
# one is silence, the other is a look), but a bare "可关单" is the wording this
# repository has already seen lie - it is exactly what the QA ``fix_needed``
# bit exists for. No declaration therefore means "no ready", which is the
# fail-closed side the contract asks for.
#
# Positions decide the state word, never table order: ``不可关单`` contains
# ``可关单``, so a negation prefix skips that hit instead of flipping it.
PM = "PM"
PM_PREFIX_RE = re.compile(r"^\s*[\[［]\s*(?:PM|supervisor)\s*[\]］]\s*", re.I)

# A bracket-wrapped span on the first line is a **heading**, not a statement:
# ``[PM] 【返工 · ISS-68 第 2 轮】pm-lwa 第十任`` is a dispatch title, and the
# ``返工`` inside it describes the work being handed out, not the state of the
# thread. Removing the span before looking for a conclusion word is what keeps
# a task book from reading as a verdict (#75).
PM_HEADING_RE = re.compile(r"[【\[［《][^】\]］》]*[】\]］》]")

# A **quoted** span is a mention, not a statement. The round-3 task book for
# this very issue is the example: ``…同批收口「关闭」误报`` quotes the word it
# is about, and reading that quotation as a closing verdict is the same failure
# as reading a task book's explanation of ``[blocked]`` as a request. Code
# spans go too - a marker shown in backticks is documentation.
PM_QUOTE_RE = re.compile(r"[「『“][^」』”]*[」』”]|`[^`\n]*`")

# The three-state table. Order carries no precedence (see
# :func:`_first_state_hit`); it only fixes which state a word belongs to.
READY_WORDS = ("可关单", "可发布", "可上线", "ready")
BLOCKED_WORDS = ("受阻", "阻塞", "返工", "blocked")
WORKING_WORDS = ("修复中", "处理中", "进行中", "working")
STATE_TABLE = tuple([(w, "ready") for w in READY_WORDS]
                    + [(w, "blocked") for w in BLOCKED_WORDS]
                    + [(w, "working") for w in WORKING_WORDS])

# Words that make a ``[PM]`` line a **conclusion candidate** (#75). Wider than
# ``STATE_TABLE`` on purpose: ``通过`` is not one of the three PM states, but
# ``[PM] 通过 #1`` announces a QA-shaped answer with no marker, and that is the
# line a caller must ask the PM to fix rather than silently drop. This table
# decides *candidacy* only - a state still needs the structured marker.
#
# The closing table is wider than the state table for the same reason, and for
# a sharper one: a conclusion word missing from it turns a real answer into
# silence, which is the failure #75 must not reintroduce (#75 round 2, P0-1).
# ``关单``/``可以关`` and the three English spellings are the shapes a PM
# actually writes when the contract says "state it on the first line".
PM_CONCLUSION_WORDS = tuple([w for w, _ in STATE_TABLE]
                            + [w for w, _ in WORD_TABLE]
                            + ["可以关", "lgtm", "approve", "done"])

# A conclusion word that describes somebody else's result is a receipt, not a
# verdict: ``[PM] 通过 QA 的复核结论`` reports QA's pass, and
# ``[PM] 关单 #80 已由 QA 通过`` reports it in the other word order. Both used
# to file "PM 结论 unreadable" and ring the exception bell for a correct
# message (5 unreadable rows on 2026-11-17, #80).
REPORTED_SUBJECTS = ("qa", "worker", "wk-", "scout", "reviewer", "at")
REPORTED_MARKERS = ("已由", "由", "经", "被")
# ``—`` and ``–`` belong here: a dash opens a side note, and a side note names
# a different agent without becoming the subject of the hit (ISS-80 P2-2).
CLAUSE_PUNCT = "，。；！？,;.!?—–"


def _clause_of(text: str, pos: int) -> str:
    """The punctuation-delimited clause that contains ``pos``.

    A clause is the unit a Chinese sentence is read in. An earlier candidate
    used a character window, which crosses commas: ``退回 #80，由 worker 重做``
    had its own dispatch read as a report of somebody else's work, and the
    exception frame was never sent (measured 2026-11-17).
    """
    start = 0
    for i in range(pos - 1, -1, -1):
        if text[i] in CLAUSE_PUNCT:
            start = i + 1
            break
    end = len(text)
    for i in range(pos, len(text)):
        if text[i] in CLAUSE_PUNCT:
            end = i
            break
    return text[start:end]


def _reports_other(text: str, start: int, end: int) -> bool:
    """Is the hit at ``[start, end)`` reporting somebody else's result?

    Two tests, both **inside one clause** - never across a comma:

    1. forward - ``通过 QA 的复核结论``: the hit is followed by an agent.
    2. anywhere in the clause - ``关单 #80 已由 QA 通过``: the agent sits five
       characters after the hit, behind a passive marker.

    A bare conclusion carries neither, so ``通过 #80`` still counts.
    """
    clause = _clause_of(text, start)
    rel = clause.find(text[start:end])
    if rel < 0:
        return False
    after = clause[rel + (end - start):].lstrip()
    if any(after.lower().startswith(s) for s in REPORTED_SUBJECTS):
        return True
    lowered = clause.lower()
    return (any(m in clause for m in REPORTED_MARKERS)
            and any(s in lowered for s in REPORTED_SUBJECTS))

# ``关单`` is a conclusion **unless it is somebody's object**. ``挡关单``,
# ``拒绝关单``, ``防止关单`` are about blocking a close, not announcing one, and
# the third-round task book that said ``本轮只 P0 挡关单`` rang every round
# (#75 round 4, P0-C). The test is the character before the word: an
# object-taking verb turns the phrase into "block/stop/refuse the closing".
CLOSING_ISSUE_WORD = "关单"
CLOSING_ISSUE_OBJECT_VERB = set("挡住止绝停拒免防阻抗压控护延拖劝禁")

# ``关闭`` is **not** in the table above. It is an ordinary verb as often as it
# is a conclusion - ``关闭窗口``/``门禁已关闭``/``会话关闭后归档`` - so it gets
# the same treatment as the one-character words: matched, then guarded.
#
# One-character closing words are a **separate table with guards**, because as
# substrings they appear inside words that say nothing: ``关于``/``关注``/
# ``相关`` are not conclusions, and neither are ``合计``/``配合``/``综合``.
# A bare ``关``/``合`` counts only when it ends the clause - the character
# after it is a verbal ending or the line ends there - and when the character
# before it is not the first half of one of those compounds. ``[PM] 关单吧 #1``
# and ``[PM] 没问题，关吧`` are conclusions; ``[PM] 关于 #42 的说明`` is not.
BARE_CLOSING_WORDS = ("关", "合")
BARE_CLOSING_AFTER = set("吧了单上掉好成")
BARE_CLOSING_BEFORE = {
    "关": set("相机关有海城过控门把开报审截攻税卡键"),
    "合": set("配综结合组符融联场集凑巧契"),
}

# ``关闭`` needs a guard of its own, and it is a different question from the
# one the single characters ask. The verb sense is told apart by what follows:
# ``关闭窗口``/``关闭后``/``关闭前`` name a thing or a moment, while a closing
# answer ends its clause or names the issue (``关闭 #42``, ``同意关闭``).
# ``已关闭``/``尚未关闭`` are the state of something, not a decision about it.
CLOSING_WORD = "关闭"
CLOSING_VERB_TAIL = set("窗门口端道闭掉后前时中过完再又了着")
# ``已关闭``/``刚关闭``/``被关闭`` are the state of something. The negation
# characters are already handled by :func:`_negated_at`.
CLOSING_STATE_HEAD = set("已刚被正将曾")

# ``不可关单`` / ``未受阻`` are not verdicts of that state; the negation is part
# of the statement, so the hit is skipped and the next one is tried.
NEGATIONS = ("不", "未", "无", "非", "别")

# Two spellings of the same declaration, both anchored at the end of the line
# like the QA ``fix_needed`` token: a token quoted mid-sentence is a mention,
# not a declaration.
#
# * ``<!-- verdict: ready|blocked|working -->`` is the contract form and takes
#   precedence. It is the only spelling that can state ``blocked`` or
#   ``working`` explicitly, so a PM who follows the contract never depends on
#   the prose word table.
# * ``<!-- verdict: ready delivery: 9300 -->`` adds the **exact delivery** the
#   verdict judges. Without it the engine has to attribute a PM verdict by
#   time ("the newest delivery that already existed"), which misfires on a
#   reworked thread: two worker assignments, and a verdict about the first
#   delivery lands on the second one's key.
# * ``<!-- ready: true|false -->`` is the older form, kept working because
#   comments written before the contract exist and must not change meaning
#   overnight.
#
# ``delivery:`` is **optional** - every comment written before this field is
# still a valid declaration. ``_DELIVERY_TOKEN`` is deliberately separate from
# the state word so a malformed value can be *reported* instead of silently
# dropped: ``delivery: abc`` is a PM who tried to be exact, and quietly
# falling back to a guess is worse than saying the value did not parse.
# The state word, then an optional exact-delivery coordinate. Both parts live in
# one token so a verdict and its coordinate can never be read from different
# places in the line.
_VERDICT_TOKEN = r"verdict\s*:\s*(ready|blocked|working)(?:\s+delivery\s*:\s*(\d+))?"
VERDICT_TOKEN_RE = re.compile(r"<!--\s*" + _VERDICT_TOKEN + r"\s*-->\s*$", re.I)
VERDICT_TOKEN_ANY_RE = re.compile(r"<!--\s*" + _VERDICT_TOKEN + r"\s*-->", re.I)
DELIVERY_TOKEN_RE = re.compile(r"<!--\s*" + _VERDICT_TOKEN + r"\s*-->\s*$", re.I)
# Anything that looks like a delivery declaration, right or wrong: used only to
# notice a malformed one.
DELIVERY_LOOSE_RE = re.compile(r"\bdelivery\s*:\s*(\S+)", re.I)

_READY_TOKEN = r"ready\s*:\s*(true|false)"
READY_TOKEN_RE = re.compile(r"<!--\s*" + _READY_TOKEN + r"\s*-->\s*$", re.I)
READY_TOKEN_ANY_RE = re.compile(r"<!--\s*" + _READY_TOKEN + r"\s*-->", re.I)


# ---------------------------------------------------------------- at verdict
#
# An ``[AT]`` first line is the fourth marker, and it is **not** a PM verdict
# with a different name. The contract (issue #57 cid 6828771423) gives the AT
# three states of its own::
#
#     ready      the work can be dispatched
#     questions  the AT has a question; a person answers it through a local link
#     blocked    the AT is held
#
# ``questions`` exists for no other role, and that is the whole reason the two
# verdicts keep separate books in the engine. Folding them into one ledger
# would make a question indistinguishable from a release answer, and the two
# are read by different gates.
#
# The states are **not** equally safe, exactly like the PM's: ``ready`` is the
# only one that moves work, so it is the only one that demands a structured
# declaration. Everything unreadable answers ``""``, which the caller treats as
# blocked (fail-closed).
AT = "AT"
AT_PREFIX_RE = re.compile(r"^\s*[\[［]\s*AT\s*[\]］]\s*", re.I)

# Position decides, never table order (see :func:`_first_state_hit`).
AT_READY_WORDS = ("可派单", "可开工", "ready")
AT_QUESTION_WORDS = ("有疑问", "待答疑", "提问", "question")
AT_BLOCKED_WORDS = ("受阻", "阻塞", "返工", "blocked")
AT_STATE_TABLE = tuple([(w, "ready") for w in AT_READY_WORDS]
                       + [(w, "questions") for w in AT_QUESTION_WORDS]
                       + [(w, "blocked") for w in AT_BLOCKED_WORDS])

# Only the trailing token is a declaration; one quoted mid-sentence is a
# mention. There is no legacy form (no AT comment predates this marker), so
# ``<!-- ready: true -->`` is **not** read for an AT line: inventing a legacy
# spelling nobody wrote is how a parser grows a second meaning by accident.
_AT_VERDICT_TOKEN = r"verdict\s*:\s*(ready|questions|blocked)"
AT_VERDICT_TOKEN_RE = re.compile(r"<!--\s*" + _AT_VERDICT_TOKEN + r"\s*-->\s*$",
                                 re.I)
AT_VERDICT_TOKEN_ANY_RE = re.compile(r"<!--\s*" + _AT_VERDICT_TOKEN + r"\s*-->",
                                     re.I)

# ``#42`` or ``owner/repo#42``. The look-behind stops ``C#7`` and ``## 42``
# from being read as a coordinate; the character class stops trailing Chinese
# punctuation from swallowing the number.
COORD_RE = re.compile(
    r"(?<![\w#/])(?:([A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*))?"
    r"#([^\s，。、,;；:：)）\]】\-]+)")
_TRAILING = "，。、,;；:：)）]】\"'`}"


def _first_state_hit(text: str, table: tuple = STATE_TABLE
                      ) -> tuple[str, str, str]:
    """``(state, word, negated)`` for the earliest usable word.

    Same rule as :func:`_first_hit`, over ``table`` (the PM table by
    default, the AT table for an ``[AT]`` line). A hit directly
    after a negation character is skipped: ``不可关单`` must not read as
    ``可关单``, and ``未受阻`` must not read as ``受阻``. A tail
    (``可关单项``) is skipped too, for the same reason ``通过项`` is.

    ``negated`` is the first word that was skipped because of a negation, and
    it is what lets the caller notice a line that both denies and declares:
    ``[PM] 不可关单 #42 <!-- ready: true -->`` has not said one thing.
    """
    lower = text.lower()
    best: tuple[int, int, str, str] | None = None
    negated = ""
    for word, state in table:
        needle = word.lower()
        start = lower.find(needle)
        while start != -1:
            before = lower[start - 1: start] if start else ""
            after = lower[start + len(needle): start + len(needle) + 1]
            if before and before in NEGATIONS:
                negated = negated or state
                start = lower.find(needle, start + 1)
                continue
            if after and after in TAILS:
                start = lower.find(needle, start + 1)
                continue
            candidate = (start, -len(needle), word, state)
            if best is None or candidate[:2] < best[:2]:
                best = candidate
            break
    if best is None:
        return "", "", negated
    return best[3], best[2], negated


def read_verdict_token(text: str) -> tuple[str | None, str, str]:
    """``(state, matched, source)`` from a trailing HTML marker.

    Recognises both spellings, and the contract form wins::

        <!-- verdict: ready|blocked|working -->   contract v1 (preferred)
        <!-- ready: true|false -->                legacy

    ``state`` is ``"ready"``, ``"blocked"``, ``"working"``, or ``None`` when
    neither marker is present. ``source`` says which one answered:
    ``"verdict"`` for the contract form, ``"marker"`` for the legacy one, ``""``
    for no marker at all.

    Two rules decide the answers that are not just "read the word":

    * **the contract form outranks the legacy form** when both are present and
      agree - it is the newer declaration, and a line carrying both is a
      comment being migrated;
    * they **must agree**. A line that says ``verdict: blocked`` and
      ``ready: true`` has not said one thing, so the answer is ``blocked``:
      the safe side, exactly like ``不可关单`` beside ``ready: true``. Two
      contract tokens that disagree also answer ``blocked``.

    Only the trailing token is a declaration; a token earlier in the line is a
    quotation. That anchor is what lets this protocol be described in a comment
    about itself.
    """
    body = text or ""
    verdicts = [m.group(1).lower() for m in VERDICT_TOKEN_ANY_RE.finditer(body)]
    legacies = [m.group(1).lower() for m in READY_TOKEN_ANY_RE.finditer(body)]
    verdict_tail = VERDICT_TOKEN_RE.search(body)
    ready_tail = READY_TOKEN_RE.search(body)
    if verdict_tail is None and ready_tail is None:
        return None, "", ""
    legacy_state = {"true": "ready", "false": "blocked"}
    if verdict_tail is not None:
        # The contract form is trailing, so it is the declaration. Anything
        # else on the line may only *contradict* it: a disagreement is itself
        # the answer, and the answer is the safe side.
        declared = verdict_tail.group(1).lower()
        token = verdict_tail.group(0).strip()
        if len(set(verdicts)) > 1 or any(
                legacy_state[val] != declared for val in legacies):
            return ("blocked",
                    " + ".join(sorted(set(verdicts) | set(legacies))), "verdict")
        return declared, token, "verdict"
    if verdicts:
        # No trailing contract token, but one appears earlier in the line and
        # the trailing token is the legacy spelling: that is a comment being
        # migrated. They must agree, and the contract form is what decides.
        want = {legacy_state[val] for val in legacies}
        if len(want) > 1 or len(set(verdicts)) > 1 or verdicts[-1] not in want:
            return ("blocked",
                    " + ".join(sorted(set(verdicts) | set(legacies))), "verdict")
        return verdicts[-1], f"<!-- verdict: {verdicts[-1]} -->", "verdict"
    # Legacy only: the bit is a single boolean, so ``false`` means the same
    # thing the contract form spells out as ``blocked``.
    if len(set(legacies)) > 1:
        # Two legacy tokens that disagree are not a declaration; the prose word
        # decides (the pre-v1 behaviour, unchanged).
        return None, "", ""
    if ready_tail.group(1).lower() == TRUE:
        return "ready", ready_tail.group(0).strip(), "marker"
    return "blocked", ready_tail.group(0).strip(), "marker"


def read_ready_token(text: str) -> tuple[bool | None, str]:
    """``(declared_ready, matched)`` - the legacy-only view of the marker.

    Kept for callers that only ask the old question. ``None`` means "no
    declaration", which is **not** the same as ``False``:
    ``<!-- ready: false -->`` is a PM saying "not ready" and it is honoured; a
    missing token only means the line never declared anything, so it cannot
    reach ``ready`` either. A contract token answers through
    :func:`read_verdict_token`; here ``verdict: ready`` reads as True and the
    other two states as ``None`` (neither of them is a legacy boolean).
    """
    state, _matched, source = read_verdict_token(text)
    if source == "marker":
        return state == "ready", _matched
    if source == "verdict":
        return (True if state == "ready" else None), _matched
    return None, ""


def _find_coord(text: str) -> tuple[int | None, str]:
    """``(issue, error)`` from the first coordinate in ``text``.

    ``error`` is ``""`` only when ``issue`` is a number. The two messages name
    what a person has to fix, and the caller decides how loud to be about it.
    """
    for match in COORD_RE.finditer(text or ""):
        repo, token = match.group(1) or "", match.group(2)
        token = token.rstrip(_TRAILING)
        if not token:
            return None, "issue coordinate is not a number"
        repo, number = issuekey.split_key(f"{repo}#{token}" if repo else token)
        if number is not None:
            return number, ""
        return None, "issue coordinate is not a number"
    return None, "no issue coordinate"


def read_delivery_token(text: str) -> tuple[int | None, str]:
    """``(delivery, error)`` from a ``delivery: <cid>`` inside the verdict marker.

    ``(None, "")`` means "no delivery field", which is the old format and is
    **not** an error: every comment written before the field existed is still a
    valid declaration, and the engine falls back to its older attribution.

    ``(None, <message>)`` means the PM named a coordinate and it is not the one
    this marker declares. That is reported rather than dropped: a PM who names
    a coordinate and gets a silent guess instead has no way to know it was
    ignored.

    **One message covers every wrong position, and that is deliberate.** The
    three shapes - ``delivery: 9300 <!-- verdict: ready -->`` (before the
    marker), ``<!-- verdict: ready --> 见 delivery: 9300`` (after it) and
    ``<!-- verdict: ready --> <!-- delivery: 9300 -->`` (its own comment) - are
    all "the coordinate was stated but is not part of this marker". Splitting
    them would ask the parser to guess intent from layout, and the reader's
    action is the same in all three: move the field inside the marker. A
    message that varies by position would also hide the one distinction that
    *does* matter, which is already carried separately: a value that is not a
    number says so.
    """
    body = text or ""
    tail = DELIVERY_TOKEN_RE.search(body)
    if tail is not None:
        value = tail.group(2)
        if value is not None:
            return int(value), ""
        # The marker is here but carries no coordinate. Something *else* on the
        # line may still name one - ``delivery: 9300 <!-- verdict: ready -->``
        # used to end up here and be dropped silently, which is exactly the
        # guess this field exists to prevent. Look around the marker only.
        remainder = body[:tail.start()] + body[tail.end():]
        stray, error = _read_stray_delivery(remainder)
        if error:
            return None, error
        return None, ""
    return _read_stray_delivery(body)


def _read_stray_delivery(text: str) -> tuple[int | None, str]:
    """``(None, error)`` for a delivery declaration outside the marker."""
    for match in DELIVERY_LOOSE_RE.finditer(text or ""):
        value = str(match.group(1) or "").strip()
        if not value.isdigit():
            return None, "delivery coordinate is not a number"
        return None, "delivery coordinate is not at the end of the verdict marker"
    return None, ""


def parse_pm_verdict(body: str) -> dict | None:
    """Three-state verdict for a ``[PM]`` first line.

    Returns ``None`` when the body is not a PM comment at all, and a dict
    otherwise::

        {"marker": "PM", "state": "ready"|"blocked"|"working"|"",
         "matched": <what decided it>, "line": <first line>,
         "issue": <int|None>, "coords_ok": <bool>, "coords_error": <str>,
         "delivery": <int|None>, "delivery_error": <str>,
         "structured": <bool>, "source": <see below>}

    ``delivery`` is the **exact delivery comment this verdict judges**, read
    from ``delivery: <cid>`` inside the trailing verdict marker. ``None`` means
    the comment uses the old format and names no delivery, so the caller must
    attribute it the older way; ``None`` with a non-empty ``delivery_error``
    means the field was present and did not parse - a PM who tried to be exact,
    whose coordinate was not readable. A malformed value never silently becomes
    "no value": that would turn a stated coordinate into a guess.

    ``source`` says which layer decided ``state``:

    * ``"verdict"`` - a trailing ``<!-- verdict: ready|blocked|working -->``.
      The contract form; it wins over everything.
    * ``"marker"`` - a trailing ``<!-- ready: true|false -->``. The legacy form:
      ``true`` reads as ``ready``, ``false`` as ``blocked``.
    * ``"prose"`` - a state word is present but **no marker is**, so ``state`` is
      ``""``. The word is kept in ``matched`` so a caller can ask the PM to add
      the marker; it never decides a state on its own.
    * ``"none"`` - nothing readable at all. ``state`` is ``""``.

    **Every state needs a structured marker.** The contract says an unmarked
    line is "blocked / not finished", and that is exactly what ``""`` means to
    the caller (fail-closed). Prose alone is not enough even for ``working``:
    the three states are one protocol, and a state that only some spellings can
    state is a state nobody can rely on.

    ``state`` is ``""`` when nothing decides it, or when ``ready`` was read
    without a usable coordinate in the **first line**. ``ready`` requires all
    three of: a trailing marker saying so, a first-line coordinate, and no
    blocked word or denial beside it. Two statements that disagree answer
    ``blocked``: a line that says both "ready" and "受阻" has not said one
    thing, and this is the failure the marker exists to stop.

    ``structured`` is True exactly when ``source`` is ``"verdict"`` or
    ``"marker"`` - the state came from a deliberate declaration, not from
    wording. It is the signal a caller uses to ask a PM to add
    ``<!-- verdict: ... -->``.

    The coordinate comes from the **first line only**. A ``#99`` mentioned in
    the body is a reference, not this verdict's subject; judging it as the
    coordinate files a release against an issue the PM never spoke about.

    ``candidate`` says whether this line is a **conclusion at all** (#75). A
    PM writes three different things under ``[PM]``: a conclusion, a dispatch,
    and a note. Only the first is this function's business, and telling them
    apart is what stops every task book from filing an exception:

    * True when a structured marker is present - a declaration is a conclusion
      by definition, and it is read even when the words around it disagree;
    * True when a conclusion word sits on the first line **outside** a bracketed
      heading; a heading is a title, and ``【返工 · ISS-68 第 2 轮】`` hands out
      work rather than reporting on it. A one-character ``关``/``合`` counts
      here only when it ends its clause - see :func:`is_pm_conclusion`;
    * False otherwise. A coordinate alone is not a conclusion
      (``[PM] #61 收单：scout 对标报告``), and neither is a bare note
      (``[PM] [PM] 知悉并落执行``). A caller that logged them would file 57
      false exceptions from one morning of dispatch traffic.

    ``state`` stays ``""`` for every non-candidate: "not my business" and "I
    could not read it" must not be the same answer, because only the second one
    asks a person to look.
    """
    line = first_line(body)
    if not line:
        return None
    five = parse_five(body)
    if five is not None:
        # ISS-99: a five-part title carries the verdict too, but only under the
        # ``裁决`` action. Every other action is not a verdict -- ``[pm-x]-[派单]``
        # says "I handed out work", and reading it as a state declaration is how
        # a dispatch title became a false ``pm verdict 'unreadable'``.
        #
        # The action word alone is not enough: ``[wk-1]-[裁决]-…`` must not read
        # as a PM verdict, or a worker could release its own work by typing one
        # word. The ``who`` segment has to name a PM-or-supervisor session, the
        # same set the ``[PM]`` prefix admits -- a five-part title must not be
        # a laxer way in than the form it replaces.
        #
        # The marker itself is unchanged: a five-part line still has to carry
        # ``<!-- verdict: ready|blocked|working delivery: <cid> -->``. Structure
        # says "this is a verdict"; the marker says *which* verdict, because
        # ``ready``/``blocked``/``working`` is three-state and no single action
        # word can express it.
        if five["do"] != "裁决":
            # 2026-11-25: ``告警`` is the charters' own word for "a person has
            # to decide this" (``session_contract.md`` §6, twelve legal
            # actions). It is not a verdict -- it declares no state and carries
            # no delivery -- but it must not be invisible either: the caller
            # reads it as an escalation and rings the exception frame. Returning
            # ``None`` here made ``[pm-x]-[告警]-[supervisor]-…`` vanish, and a
            # real request for a supervisor sat unanswered for 82 minutes
            # (#130 cid 7154622252). ``escalation_only`` says "this is a
            # request, not a verdict", so the caller cannot mistake it for one.
            if five["do"] == "告警" and _is_pm_or_supervisor_key(five["who"]):
                return {
                    "marker": "PM", "state": "", "matched": "",
                    "line": line, "issue": None, "coords_ok": False,
                    "coords_error": "", "delivery": None, "delivery_error": "",
                    "structured": False, "source": "escalation",
                    "candidate": True, "escalation_only": True,
                    "five": five,
                }
            return None
        if not _is_pm_or_supervisor_key(five["who"]):
            return None
        text = line
    elif PM_PREFIX_RE.match(line):
        text = _strip_prefix(line, PM_PREFIX_RE)
    else:
        return None
    declared, token, token_source = read_verdict_token(text)
    prose_state, prose_word, negated = _first_state_hit(text)
    issue, coords_error = _find_coord(text)
    delivery, delivery_error = read_delivery_token(text)
    if delivery_error and not coords_error:
        # The delivery coordinate is a coordinate too: a bad one is reported in
        # the same field so a caller has one place to read.
        coords_error = delivery_error
    coords_ok = issue is not None and not coords_error
    state, source, matched = "", "none", ""
    if declared is not None:
        # A line that both denies and declares has not said one thing. The
        # safe side wins: a release announced off a self-contradicting line is
        # the failure this marker exists to stop.
        if prose_state == "blocked" or negated == "ready":
            state = "blocked"
            matched = " + ".join(x for x in (token, prose_word or "不可关单") if x)
        else:
            state, matched = declared, token
        source = token_source
    elif prose_state:
        # A state word with no marker: the contract's "unmarked means blocked",
        # and the word is reported so a caller can ask for the marker.
        source, matched = "prose", prose_word
    if state == "ready" and not coords_ok:
        # "No coordinate, no verdict" - a release frame that names no issue
        # cannot be acted on, and guessing one is how a wrong issue closes.
        state = ""
    return {"marker": PM, "state": state, "matched": matched, "line": line,
            "issue": issue, "coords_ok": coords_ok,
            "coords_error": coords_error, "delivery": delivery,
            "delivery_error": delivery_error,
            "structured": source in ("verdict", "marker"), "source": source,
            "candidate": is_pm_conclusion(text,
                                          structured=source in ("verdict",
                                                                "marker"))}


def is_pm_conclusion(text: str, *, structured: bool = False) -> bool:
    """Is a ``[PM]`` first line a conclusion rather than a dispatch or a note?

    Two inputs, and neither of them is "the body happens to contain the word
    ``verdict``":

    * a structured marker - the verdict itself;
    * a conclusion word outside a bracketed heading - ``[PM] 可关单 #42``.

    A coordinate on its own is not a conclusion: ``[PM] #61 收单：scout 对标报告``
    names an issue and reports work, it does not answer for it.

    Headings are removed first. ``【返工 · ISS-68 第 2 轮】`` is a dispatch
    title, and reading its ``返工`` as the thread's state is the false blocked
    this exists to remove.

    A **bare** ``关``/``合`` is guarded rather than matched as a substring:
    ``关于``/``相关``/``合計`` are ordinary words, and reading them as "close
    it" would file an exception on every note that mentions one. The guard
    asks two questions of each occurrence - is the character before it part of
    such a compound, and does the character after it end the clause (a verbal
    ending, whitespace, punctuation, or the end of the line).
    """
    if structured:
        return True
    raw = PM_HEADING_RE.sub(" ", text or "")
    lowered = raw.lower()
    for word in PM_CONCLUSION_WORDS:
        needle = word.lower()
        start = lowered.find(needle)
        while start != -1:
            after = lowered[start + len(needle): start + len(needle) + 1]
            if not _negated_at(lowered, start) and \
                    not _closing_is_object(lowered, start) and \
                    not _reports_other(raw, start, start + len(needle)) and \
                    not (after and after in TAILS):
                return True
            start = lowered.find(needle, start + 1)
    # The guards below read the text **with quoted spans removed**. That is the
    # opposite of the table above, and deliberately so: a quoted ``可关单`` is
    # still a conclusion (it is what a PM writes when quoting their own
    # answer), but a quoted ``关闭窗口`` is a mention of a verb, and letting
    # the guard read it would file an exception on every explanation (#75
    # round 4, P0-B).
    body = PM_QUOTE_RE.sub(" ", raw)
    lowered = body.lower()
    start = lowered.find(CLOSING_ISSUE_WORD)
    while start != -1:
        before = lowered[start - 1: start] if start else ""
        if before not in CLOSING_ISSUE_OBJECT_VERB and \
                not _negated_at(lowered, start) and \
                not _reports_other(body, start, start + len(CLOSING_ISSUE_WORD)):
            return True
        start = lowered.find(CLOSING_ISSUE_WORD, start + 1)
    for word in BARE_CLOSING_WORDS:
        start = lowered.find(word)
        while start != -1:
            before = lowered[start - 1: start] if start else ""
            after = lowered[start + 1: start + 2]
            if before not in BARE_CLOSING_BEFORE[word] and \
                    not _negated_at(lowered, start) and \
                    not _closing_is_object(lowered, start) and \
                    not _reports_other(body, start, start + 1) and \
                    (not after or after in BARE_CLOSING_AFTER
                     or after in " \t，。、,;；:：!！?？#-—()（）"):
                return True
            start = lowered.find(word, start + 1)
    start = lowered.find(CLOSING_WORD)
    while start != -1:
        before = lowered[start - 1: start] if start else ""
        after = lowered[start + len(CLOSING_WORD):
                        start + len(CLOSING_WORD) + 1]
        # ``关闭窗口``/``关闭后``/``已关闭`` describe a thing or a moment; a
        # closing answer ends its clause or names the issue. The verb tail and
        # the state head are the tests, because the answer forms carry neither.
        if before not in CLOSING_STATE_HEAD and \
                not _negated_at(lowered, start) and \
                not _reports_other(body, start, start + len(CLOSING_WORD)) and \
                not (after and after in CLOSING_VERB_TAIL):
            return True
        start = lowered.find(CLOSING_WORD, start + 1)
    return False


def _closing_is_object(text: str, index: int) -> bool:
    """Does the hit at ``index`` sit inside an "object of a verb" phrase?

    ``挡关单``/``拒绝关单``/``防止关单`` are about blocking a close. The wider
    table reaches the same place through ``可关单`` (which contains ``关单``),
    and the single-character pass reaches it through the bare ``关``, so the
    question is asked of every closing hit: does a ``关单`` start here or one
    character later, and is an object-taking verb just before it?
    """
    for offset in (0, 1):
        at = index + offset
        if text[at:at + len(CLOSING_ISSUE_WORD)] != CLOSING_ISSUE_WORD:
            continue
        i = at - 1
        steps = 0
        while i >= 0 and steps < 2:
            ch = text[i]
            if ch in CLOSING_ISSUE_OBJECT_VERB:
                return True
            if ch in "可将以要会能":
                i -= 1
                steps += 1
                continue
            return False
    return False


def _negated_at(text: str, index: int) -> bool:
    """Is the hit at ``index`` denied by a negation just before it?

    ``不可关单`` denies the release, but the word ``可关单`` starts one
    character after the ``不``, and the bare ``关`` starts two. Checking only
    the immediately preceding character reads both as the opposite answer, so
    the modifier characters a negation travels through (``可``/``能``/``该``…)
    are stepped over first. ``[PM] 未可关单`` and ``[PM] 不可关单`` must answer
    the same way as ``[PM] 未关``.
    """
    i = index - 1
    steps = 0
    while i >= 0 and steps < 3:
        ch = text[i]
        if ch in NEGATIONS:
            return True
        if ch in "可能该会好就都也":
            i -= 1
            steps += 1
            continue
        return False
    return False




def read_at_verdict_token(text: str) -> tuple[str | None, str, str]:
    """``(state, matched, source)`` from a trailing ``<!-- verdict: ... -->``.

    ``state`` is ``"ready"``, ``"questions"``, ``"blocked"`` or ``None``, and
    ``source`` is ``"verdict"`` when a declaration was read, ``""`` otherwise.

    Two wrapped tokens that disagree answer ``blocked``: a line that declares
    two states has not said one thing, and the safe side is the one that moves
    nothing. Only the **trailing** token is the declaration - the anchor is
    what lets this protocol be described in a comment about itself.
    """
    body = text or ""
    found = [m.group(1).lower() for m in AT_VERDICT_TOKEN_ANY_RE.finditer(body)]
    tail = AT_VERDICT_TOKEN_RE.search(body)
    if tail is None:
        return None, "", ""
    if len(set(found)) > 1:
        return "blocked", " + ".join(sorted(set(found))), "verdict"
    return tail.group(1).lower(), tail.group(0).strip(), "verdict"


def parse_at_verdict(body: str) -> dict | None:
    """Three-state verdict for an ``[AT]`` first line.

    Returns ``None`` when the body is not an AT comment, and otherwise::

        {"marker": "AT", "state": "ready"|"questions"|"blocked"|"",
         "matched": <what decided it>, "line": <first line>,
         "issue": <int|None>, "coords_ok": <bool>, "coords_error": <str>,
         "structured": <bool>, "source": "verdict"|"prose"|"none"}

    **There is no ``delivery`` field, on purpose.** A PM verdict judges one
    delivery, so it names one. An AT verdict judges *whether the work can be
    dispatched at all*, and a rework thread has several deliveries - the AT was
    never talking about one of them. Copying the field would invite the engine
    to attribute an AT answer to a delivery by time, which is the guess the
    ``delivery:`` field exists to prevent on the PM side.

    The coordinate is still mandatory: **no coordinate, no verdict**, for every
    state. A question about an unnamed issue cannot be answered, and a dispatch
    decision against an unnamed issue cannot be acted on, so an unusable
    coordinate answers ``""`` and the caller treats that as blocked.

    ``source`` is ``"verdict"`` for a trailing marker, ``"prose"`` for a state
    word with no marker (``state`` stays ``""`` and the word is reported so a
    caller can ask for the marker), and ``"none"`` for nothing readable.
    """
    line = first_line(body)
    if not line or not AT_PREFIX_RE.match(line):
        return None
    text = _strip_prefix(line, AT_PREFIX_RE)
    declared, token, token_source = read_at_verdict_token(text)
    prose_state, prose_word, negated = _first_state_hit(text, AT_STATE_TABLE)
    issue, coords_error = _find_coord(text)
    coords_ok = issue is not None and not coords_error
    state, source, matched = "", "none", ""
    if declared is not None:
        # Two statements that disagree have not said one thing. Unlike the PM
        # table (which only overrides on ``blocked``), any disagreeing prose
        # word blocks: ``[AT] 有疑问 ... <!-- verdict: ready -->`` must not
        # dispatch, and ``[AT] 不可派单 #1 <!-- verdict: ready -->`` is the
        # negation form of the same failure.
        if (prose_state and prose_state != declared) or negated == "ready":
            state = "blocked"
            matched = " + ".join(x for x in (token, prose_word or "不可派单") if x)
        else:
            state, matched = declared, token
        source = token_source
    elif prose_state:
        source, matched = "prose", prose_word
    if state and not coords_ok:
        state = ""
    return {"marker": AT, "state": state, "matched": matched, "line": line,
            "issue": issue, "coords_ok": coords_ok,
            "coords_error": coords_error,
            "structured": source == "verdict", "source": source}

def parse_review(body: str) -> dict | None:
    """``{"marker", "verdict", "matched", "line"}`` for a ``[QA]`` first line.

    ``verdict`` is ``"pass"``, ``"reject"`` or ``""`` (no readable verdict, so a
    person decides - the parser never guesses). ``None`` means "not a QA
    comment at all", which is a different answer from "a QA comment whose
    verdict is unreadable".

    ``fix_needed``/``fix_matched``/``fix_structured`` are **appended** to that
    shape and never change how ``verdict`` is decided: they answer "does this
    review still ask for work", which is what decides whether the release goes
    to the supervisor. ``fix_structured`` is False whenever the answer is the
    fail-safe default rather than a marker - that is the signal a caller uses to
    ask a person to put the marker in.
    """
    line = first_line(body)
    if not line:
        return None
    five = parse_five(body)
    if five is not None:
        # ISS-99: a five-part title replaces the ``[QA]`` prefix, so the verdict
        # comes from the action word instead of the prose. ``退回`` is a reject;
        # ``完工`` is a pass. Every other action is not a review at all -- a
        # ``[qa-x]-[接单]-…`` line says "I took the job", not "I judged it".
        #
        # ``who`` must name a QA session, for the same reason the PM route needs
        # a ``pm-`` key: ``完工`` is also how every worker reports a delivery, so
        # without this check a worker could pass its own work by typing one
        # word. The ``[QA]`` prefix it replaces never let that happen.
        if five["do"] not in ("退回", "完工"):
            return None
        if not _is_qa_key(five["who"]):
            return None
        verdict, matched = ("reject", "退回") if five["do"] == "退回" else ("pass", "完工")
        fix_needed, fix_matched, fix_structured = read_fix_token(line)
        return {"marker": QA, "verdict": verdict, "matched": matched, "line": line,
                "fix_needed": fix_needed, "fix_matched": fix_matched,
                "fix_structured": fix_structured, "five": five}
    if not QA_PREFIX_RE.match(line):
        return None
    text = _strip_qa_prefix(line)
    fix_needed, fix_matched, fix_structured = read_fix_token(text)
    verdict, matched = "", ""
    clause = CLAUSE_RE.search(text)
    if clause:
        hit = _first_hit(text[clause.end():])
        if hit:
            verdict, matched = hit
    if not verdict:
        # No clause, or a clause with nothing readable in it: judge the line.
        hit = _first_hit(text)
        if hit:
            verdict, matched = hit
    return {"marker": QA, "verdict": verdict, "matched": matched, "line": line,
            "fix_needed": fix_needed, "fix_matched": fix_matched,
            "fix_structured": fix_structured}
