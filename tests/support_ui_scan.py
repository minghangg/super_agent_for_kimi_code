"""Static scan helpers shared by the two workbench stylesheet test files (#175).

Why this module exists
----------------------
r2 split ``test_workbench_ui_base.py`` by subject — "page markup asks for a class,
the sheet answers" in one file, "one token source" in the other — and copied the
seven scan helpers into both. The copies were byte-identical (QA 7349647299
P1-C, 116 duplicate lines), and that is not a style complaint: **these helpers
are the guard**. P1-A and P1-B of the same round were both "the guard was looking
in the wrong place", so two copies mean the next fix lands in one file while the
other keeps missing the same defect.

The precedent is :mod:`page_support` (test scaffolding lives here, not in
``super_agent``), for the same reason: no product code imports it, and the
dependency rule for shipped modules should not have to mention it.

What the scan can and cannot see
--------------------------------
* **Literal attributes** — ``class="a b"`` in either quote style, with the tag it
  sits on. This is what most markup is.
* **Interpolated attributes** — ``class="block {cls}"``: the static half is the
  *prefix*, and a styled class must start with it.
* **String constants that look like a class** — ``"state--ok" if ... else
  "state--warn"`` assigns the value of a class attribute through a variable, so
  no ``class=`` literal exists to scan. Those names are collected and checked
  against the stylesheet **without** an element (a rule for any element counts),
  because the element a variable ends up on cannot be known statically. This is
  the hole QA P1-A found: ``span.state--warn`` was live markup with no rule and
  the scan reported nothing.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: A ``class=`` attribute in either quote style. Single quotes were silently
#: skipped in r1, which is the same hole in a narrower form (QA 7347713886 附带).
CLASS_ATTR = re.compile(r"""class=(?:"([^"]*)"|'([^']*)')""")

#: A start tag that carries a ``class=`` attribute, in either quote style.
ELEMENT_ATTR = re.compile(
    r"""<([a-zA-Z][\w-]*)\b[^>]*?\bclass=(?:"([^"]*)"|'([^']*)')""")

#: A Python string constant shaped like a modifier class (``state--warn``).
#: Matched **with its quotes**, so a comment mentioning the name is not a hit and
#: a name only ever built at run time by concatenation is still out of reach —
#: this closes the variable-assignment hole, not every conceivable one.
MODIFIER_CONST = re.compile(r"""["']([a-z][a-z0-9]*(?:-[a-z0-9]+)*--[a-z][\w-]*)["']""")


def markup_modules() -> list[Path]:
    """Every module that can emit a ``class=`` attribute.

    Not ``*page*.py``: since #175 the shell and the two shared fragments
    (``workbench_ui_shell``, ``workbench_ui_states``, ``workbench_ui_envelope``)
    emit markup without being named "page", and r1's glob left them unscanned —
    an injected ``class="eyebrow zzneverstyled"`` in the shell stayed green
    (QA 7347713886 P1-2). The scan is by content, not by filename, so the next
    module that grows markup is covered the moment it exists.
    """
    return [path for path in sorted((ROOT / "super_agent").glob("workbench_ui_*.py"))
            if CLASS_ATTR.search(path.read_text(encoding="utf-8"))]


def class_tokens(raw: str) -> tuple[list[str], list[str]]:
    """Split one ``class`` attribute into ``(literal names, placeholder prefixes)``.

    ``class="block {cls}"`` and ``class="expiry expiry--{state}"`` are both real
    markup, and treating the second word as a literal name would ask the
    stylesheet to define the string ``expiry--{state}`` (r2 red). What can be
    checked without running the page is the **prefix**: if a token interpolates,
    at least one styled class must start with the part before the brace, or the
    page is naming a family the base never styles.
    """
    names, prefixes = [], []
    for token in raw.split():
        if "{" not in token:
            names.append(token)
            continue
        prefix = token.split("{", 1)[0]
        if prefix:
            prefixes.append(prefix)
    return names, prefixes


def classes_used() -> dict[str, set[str]]:
    """``class -> files that name it``, from literal attributes in every module.

    A regular expression rather than the AST on purpose: the class attribute is
    built by f-strings in several places, and the point is which *names* appear,
    not which values.
    """
    used: dict[str, set[str]] = {}
    for path in markup_modules():
        text = path.read_text(encoding="utf-8")
        for double, single in CLASS_ATTR.findall(text):
            names, _prefixes = class_tokens(double or single)
            for name in names:
                used.setdefault(name, set()).add(path.name)
    return used


def class_prefixes() -> dict[str, set[str]]:
    """``placeholder prefix -> files``, the half a static scan can still check."""
    out: dict[str, set[str]] = {}
    for path in markup_modules():
        text = path.read_text(encoding="utf-8")
        for double, single in CLASS_ATTR.findall(text):
            _names, prefixes = class_tokens(double or single)
            for prefix in prefixes:
                out.setdefault(prefix, set()).add(path.name)
    return out


#: A ``class`` attribute that interpolates one variable: the tag it sits on is
#: the element that variable's value lands on.
VAR_TEMPLATE = re.compile(
    r"""<([a-zA-Z][\w-]*)[^>]*?class="[^"]*\{(\w+)\}""")


def modifier_bindings() -> dict[str, dict[str | None, set[str]]]:
    """``modifier class -> tag or None -> files``.

    Two facts are read per module and joined:

    * **which names a variable can take** — the string constants on the line that
      assigns it (``cls = "state--ok" if ... else "state--warn"``);
    * **which tag that variable is interpolated into** — ``<span class="state
      {cls}">`` says a span, so a rule for ``section`` is not an answer.

    When the second fact is missing the tag stays ``None`` and the caller judges
    with the wider "is this name styled anywhere" rule. Inferring the tag where it
    *is* available matters: QA 7349647299 P1-A was a ``state--warn`` badge that
    had ``section.block.state--warn`` but no span rule, and a name-only judgement
    called that covered.
    """
    out: dict[str, dict[str | None, set[str]]] = {}
    for path in markup_modules():
        text = path.read_text(encoding="utf-8")
        assigned: dict[str, set[str]] = {}
        for line in text.splitlines():
            if "=" not in line:
                continue
            names = MODIFIER_CONST.findall(line)
            if not names:
                continue
            var = line.split("=", 1)[0].strip().split()[-1]
            assigned.setdefault(var, set()).update(names)
        tags: dict[str, set[str]] = {}
        for tag, var in VAR_TEMPLATE.findall(text):
            tags.setdefault(var, set()).add(tag.lower())
        for var, names in assigned.items():
            for name in names:
                bucket = out.setdefault(name, {})
                for tag in tags.get(var, ()):
                    bucket.setdefault(tag, set()).add(path.name)
                if var not in tags:
                    bucket.setdefault(None, set()).add(path.name)
    return out


def modifier_constants() -> dict[str, set[str]]:
    """``modifier class -> files`` from string constants, element unknown.

    ``cls = "state--ok" if restart == "immediate" else "state--warn"`` puts a
    class on the page without ever writing ``class="..."``, so the literal scan
    cannot see it. Those names are collected here and judged by the wider rule in
    :func:`is_styled_anywhere` — the element is genuinely unknown, and inventing
    one would be worse than not checking it.
    """
    out: dict[str, set[str]] = {}
    for path in markup_modules():
        text = path.read_text(encoding="utf-8")
        for name in MODIFIER_CONST.findall(text):
            out.setdefault(name, set()).add(path.name)
    return out


def used_elements() -> dict[str, dict[str, set[str]]]:
    """``class -> tag -> co-classes``, read from every markup module.

    :func:`classes_used` answers "is this name mentioned"; this answers "*where*",
    which is what a selector has to match. The difference is the whole of QA
    7347713886's second half: ``notices`` was "defined" only as
    ``section.notices`` while five modules print a paragraph with that class, and
    ``state--ok`` only as ``section.block.state--ok`` while the audit page prints
    a span with it. Both read as covered to a name-only check.
    """
    used: dict[str, dict[str, set[str]]] = {}
    for path in markup_modules():
        text = path.read_text(encoding="utf-8")
        for tag, double, single in ELEMENT_ATTR.findall(text):
            names, _prefixes = class_tokens(double or single)
            for name in names:
                peers = used.setdefault(name, {}).setdefault(tag, set())
                peers.update(other for other in names if other != name)
    return used


def selectors(sheet: str) -> list[str]:
    """Every rule's selector text, in document order, at-rules excluded.

    A brace-counting scan rather than one regex: a selector may sit inside
    ``@media``/``@layer`` and a regex that ignores nesting reports the wrapper as
    a selector, which is how a name in an at-rule prelude would look styled.
    """
    sheet = re.sub(r"/\*.*?\*/", "", sheet, flags=re.DOTALL)
    out, buf, depth = [], [], 0
    for char in sheet:
        if char == "{":
            head = "".join(buf).strip()
            buf = []
            depth += 1
            if head.startswith("@"):
                continue
            out.append(head)
        elif char == "}":
            buf = []
            depth = max(0, depth - 1)
        else:
            buf.append(char)
    return out


def compounds(sheet: str) -> list[tuple[str | None, frozenset[str]]]:
    """``(type selector or None, classes)`` for the last compound of each part.

    Only the last compound: ``, .grid button { ... }`` styles a button *inside*
    the grid, and reading that as "``grid`` is styled" is how ``/config/write``
    shipped a bare form.
    """
    out: list[tuple[str | None, frozenset[str]]] = []
    for selector in selectors(sheet):
        for part in selector.split(","):
            tokens = part.strip().split()
            if not tokens:
                continue
            compound = tokens[-1]
            tag = re.match(r"([a-zA-Z][\w-]*)", compound)
            out.append((tag.group(1).lower() if tag else None,
                        frozenset(re.findall(r"\.([A-Za-z][\w-]*)", compound))))
    return out


def is_styled_anywhere(sheet: str, name: str) -> bool:
    """Whether any rule names ``name`` on any element.

    The judgement for :func:`modifier_constants`: the element is unknown, so the
    question has to be the weaker "does the sheet answer this name at all". A
    wider rule than :func:`compounds` gives the element-matching case — using
    this one there would call ``section.notices`` a rule for a paragraph.
    """
    return any(name in classes for _tag, classes in compounds(sheet))


__all__ = ["CLASS_ATTR", "ELEMENT_ATTR", "MODIFIER_CONST", "ROOT", "VAR_TEMPLATE",
           "class_prefixes", "class_tokens", "classes_used", "compounds",
           "is_styled_anywhere", "markup_modules", "modifier_bindings",
           "modifier_constants", "selectors", "used_elements"]
