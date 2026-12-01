"""The six ctx-gate thresholds: their defaults, and the config that overrides them.

Why this module exists (#173)
-----------------------------
The numbers used to be literals inside :mod:`super_agent.ctx_gate`. The user's
2026-11-30 ruling -- "所有的阈值……都应该来自配置文档" -- makes them deployment
data, and a module that also decides verdicts is the wrong owner for data. This
file holds the table, the parser and the sentences; ``ctx_gate`` keeps the
decision matrix and reads the same names it always read.

Three layers, and none of them guesses:

1. ``agent.json`` → ``ctx_gate.thresholds.<name>`` (the section already exists
   for ``ctx_gate.ledger_file``; this is the same section, not a new one);
2. the built-in defaults in :data:`DEFAULTS` -- an unconfigured checkout behaves
   exactly as it did before this module existed;
3. nothing else. There is no environment variable: these are not paths, and a
   second channel would be a second answer.

Two rules shape the parsing:

* **A missing key is not an error.** Absent section, absent key, partial table:
  each answers the default silently, because "not configured" is the normal
  state of a fresh clone. A **misspelled** key is a different fact and is not
  silent: it says the user tried to configure a line the gate never saw.
* **A wrong value is loud.** A negative number, a number above 1, a string, a
  ``true``, a table that is not an object, an unknown key, or a pair that
  crosses over (``pm_warn >= pm_refuse``) all produce a WARN naming the key, the
  value it read and the default it used. Silently running on a value nobody
  chose is the failure mode #155 is about.

Ordering violations take one step further: the whole section falls back to the
defaults. A pair like ``refuse >= handoff`` has no innocent member -- either
number could be the typo -- so picking one to keep would leave half a section
in force and a reader unable to tell which half. Every declared key is then
recorded as rejected, so the config page cannot answer "value 0.6, source:
config" for a file that says 0.80.
"""
from __future__ import annotations

import math
import sys
from typing import Any

#: The private key this module reads. Same section ``ctx_gate.ledger_file`` lives in.
TABLE_KEY = "ctx_gate.thresholds"

#: The six numbers, in the order the gate applies them. The values are the
#: 2026-11-14/2026-11-10 rulings restated as data: one-shot 35, long-lived 60,
#: pm- 40/50, handoff 75, hard cap 90.
DEFAULTS: dict[str, float] = {
    "oneshot_refuse": 0.35,
    "refuse": 0.60,
    "pm_warn": 0.40,
    "pm_refuse": 0.50,
    "handoff": 0.75,
    "force_hard": 0.90,
}

#: What each number means, for the config page and for whoever reads the file.
NOTES: dict[str, str] = {
    "oneshot_refuse": "一次性 worker/QA 的拒绝线：到了另起新会话（--force 也不能越过）",
    "refuse": "长命角色的拒绝线：应交接后再派",
    "pm_warn": "pm- 系预警线：开始准备交接档",
    "pm_refuse": "pm- 系拒绝线：先交接再派",
    "handoff": "强制交接线：长命助手必须先写交接档换会话",
    "force_hard": "硬顶：连 --force 也不放行",
}

NAMES: tuple[str, ...] = tuple(DEFAULTS)

#: Pairs where the lower number must stay **strictly** below the upper one, and
#: the sentence a reader gets when it does not. Strict, not lax: an equal pair
#: hides one branch of the matrix behind the other.
CONSTRAINTS: tuple[tuple[str, str, str], ...] = (
    ("oneshot_refuse", "handoff", "oneshot_refuse 必须小于 handoff"),
    ("pm_warn", "pm_refuse", "pm_warn 必须小于 pm_refuse"),
    ("refuse", "handoff", "refuse 必须小于 handoff"),
    ("handoff", "force_hard", "handoff 必须小于 force_hard"),
)


def _declared(doc: Any) -> Any:
    """The raw ``ctx_gate.thresholds`` node; ``None`` when nobody declared one.

    ``doc`` is the parsed private document when the caller already has it (the
    config page does), and ``None`` means "ask the one loader". Asking the loader
    here rather than at import keeps ``import super_agent.ctx_gate_thresholds``
    side-effect free, the same rule the rest of the package follows.
    """
    if doc is None:
        from . import agent_config

        return agent_config.get(TABLE_KEY)
    node = doc.get("ctx_gate") if isinstance(doc, dict) else None
    return node.get("thresholds") if isinstance(node, dict) else None


def _number(raw: Any) -> float | None:
    """``raw`` as a ratio in 0..1, or ``None`` when it is not one.

    ``bool`` is rejected on purpose: ``True`` is an ``int`` in Python, so a
    ``"force_hard": true`` would otherwise silently become the number 1.0 and
    look like a deliberate hard cap.
    """
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    value = float(raw)
    if not math.isfinite(value) or value < 0 or value > 1:
        return None
    return value


def apply(module, doc: Any = None) -> dict[str, float]:
    """Rebind ``module``'s six threshold names to the effective values.

    The names live in :mod:`super_agent.ctx_gate` and its decision matrix reads
    them as globals, so they are rebound **on the module object** rather than
    passed down: threading six numbers through every branch would be a rewrite of
    a matrix this ticket freezes (#173 边界). ``PM_TIERS`` is updated in place
    because callers may already hold a reference to it.
    """
    values = report(doc)
    module.THRESHOLD_ONESHOT_REFUSE = values["oneshot_refuse"]
    module.THRESHOLD_REFUSE = values["refuse"]
    module.THRESHOLD_HANDOFF = values["handoff"]
    module.THRESHOLD_FORCE_HARD = values["force_hard"]
    module.PM_TIERS.update({"warn": values["pm_warn"],
                            "refuse": values["pm_refuse"]})
    return values


def pct(ratio: float) -> str:
    """A threshold as the percentage its message quotes (``0.75`` -> ``75%``).

    One formatter, because a message that said "≥ 75%" while the gate applied a
    configured 0.80 would be worse than no number at all (#173).
    """
    return f"{ratio * 100:.0f}%"


def reload(module, doc: Any = None) -> dict[str, float]:
    """Refresh ``module``'s six lines from config; return what is in force.

    The stable entry point for the gate and its tests: the rebinding rule is
    :func:`apply`, and keeping the name here means ``ctx_gate`` holds no logic
    of its own about thresholds.
    """
    return apply(module, doc)


def _parse(doc: Any = None) -> tuple[dict[str, float], dict[str, str], list[str]]:
    """``(values, rejected, problems)``; ``rejected`` maps a name to why it lost.

    The three answers are separate because the two callers need different ones:
    the gate wants the sentences to print, the page wants to say **which row**
    fell back. Deriving one from the other by matching text would couple the
    renderer to the wording.

    Three kinds of "not what you wrote", all of them loud (#173 QA P1-2/P1-3):

    * a **known key with a bad value** -- that row falls back, the rest stay;
    * a **crossed pair** -- the whole section falls back, and every declared key
      is recorded as rejected, because the page must not answer "value 0.6,
      source: config" for a file that says 0.80;
    * an **unknown key** -- a typo (`handof`) is not the same fact as "nobody
      configured this". Ignoring it means the user believes a line is in force
      when the gate never saw it, which is the silent failure #155 names.
    """
    values = dict(DEFAULTS)
    rejected: dict[str, str] = {}
    problems: list[str] = []
    table = _declared(doc)
    if table is None:
        return values, rejected, problems
    if not isinstance(table, dict):
        problems.append(f"{TABLE_KEY} 应为对象，实际是 {type(table).__name__}；"
                        f"整节按默认值")
        return values, rejected, problems
    unknown = sorted(str(key) for key in table if key not in NAMES)
    if unknown:
        problems.append(f"{TABLE_KEY} 有未识别的键 {', '.join(unknown)}"
                        f"（可用键：{', '.join(NAMES)}）；已忽略")
    for name in NAMES:
        if name not in table:
            continue
        number = _number(table[name])
        if number is None:
            rejected[name] = (f"{TABLE_KEY}.{name}={table[name]!r} 不是 0 到 1 "
                              f"之间的数；回退默认 {DEFAULTS[name]:g}")
            problems.append(rejected[name])
            continue
        values[name] = number
    broken = [rule for rule in CONSTRAINTS
              if values[rule[0]] >= values[rule[1]]]
    if broken:
        for low, high, sentence in broken:
            problems.append(f"{TABLE_KEY}：{sentence}（{low}={values[low]:g}，"
                            f"{high}={values[high]:g}）")
        whole = (f"{TABLE_KEY}：两项互相约束、无法判定哪一个是笔误，"
                 f"整节回退默认值")
        problems.append(whole)
        for name in NAMES:
            if name in table:
                rejected[name] = whole
        return dict(DEFAULTS), rejected, problems
    return values, rejected, problems


def resolve(doc: Any = None) -> tuple[dict[str, float], list[str]]:
    """``(effective values, problems)`` -- never raises, never prints.

    The split exists so both callers get what they need from one parse: the gate
    prints the problems as WARN lines, while the config page still has to render
    a page when the values are wrong, so it shows them beside the numbers.
    """
    values, _rejected, problems = _parse(doc)
    return values, problems


def report(doc: Any = None) -> dict[str, float]:
    """The effective values, with every problem printed as one WARN line.

    This is what the gate's CLI calls. One line per problem, on stderr, before
    the decision: a threshold nobody chose must be visible in the run that used
    it, not only in a page somebody might open later.
    """
    values, problems = resolve(doc)
    for line in problems:
        print(f"[ctx-gate] WARN {line}", file=sys.stderr)
    return values


def page_rows(doc: Any = None) -> list[dict]:
    """The six rows the read-only config page renders, with their provenance.

    ``value`` is what the gate applies **now**; ``default`` is the shipped
    number; ``source`` says which came out. A row whose configured value was
    rejected carries its own ``problem``, so the page can say why it shows the
    default instead of the file's number.
    """
    values, rejected, _problems = _parse(doc)
    declared = _declared(doc)
    declared = declared if isinstance(declared, dict) else {}
    rows = []
    for name in NAMES:
        in_file = name in declared
        rows.append({
            "group": "ctx_gate", "name": name, "value": values[name],
            "note": NOTES[name], "default": DEFAULTS[name],
            "source": "配置" if in_file and name not in rejected else "默认",
            "editable": False, "problem": rejected.get(name, ""),
        })
    return rows
