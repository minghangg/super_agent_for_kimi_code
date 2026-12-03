"""The workbench base stylesheet: tokens from one source, rules in five layers (#175).

The page inserts this string as a value, so it needs no escaping and must not
contain a format brace.
"""
from __future__ import annotations

from .workbench_ui_tokens import TOKENS

# The tokens live in :mod:`workbench_ui_tokens`; every rule below names one
# rather than writing a colour or a size. Before #175 this file carried its own
# 17 ``--ui-*`` literals and 51 rules flat with no layers, while ``at_style``
# carried 14 of the same names and ``reporter_style`` a third, unrelated
# vocabulary -- three palettes on one machine, three places for a colour to drift.
#
# **Why the layers matter.** A rule in ``components`` beats one in ``base``
# because of the declared order, not because of where it happens to sit in the
# file, so moving a rule can no longer change which of two wins.
#
# **The class vocabulary is closed** (#175 criterion 2): ``chip``, ``expiry``,
# ``tag`` and ``grid`` were named by pages while being undefined here, so
# ``/config/write`` rendered its fields as bare controls. They are defined below,
# and ``tests/test_workbench_ui_base.py`` now refuses a page that names a class
# this file does not style.
_RULES = """
@layer reset {
  *, *::before, *::after { box-sizing: border-box; }
  body, h1, h2, h3, p, dl, dd { margin: 0; }
  dd { margin-inline-start: 0; }
}

@layer base {
  /* A paragraph keeps its paragraph spacing (#175 r2, QA 7347713886 P1-3).

     ``reporter_style``'s reset zeroes ``p`` because its layout carries every gap
     in a grid (``.shell-gap``/``.card-gap``). This page is ordinary flow: no grid
     wraps the body text, so the same reset made adjacent ``<p>`` touch —
     ``/config/write`` printed ten ``</p><p>`` pairs with no space between them.
     The rule that restores it belongs in ``base`` rather than by deleting the
     reset line, so the reset stays one predictable zeroing and the page's own
     vertical rhythm is stated where a reader looks for it. */
  p { margin-block: 0 var(--ui-space-3); }
  p:last-child { margin-block-end: 0; }
  body {
    background: var(--ui-paper);
    color: var(--ui-ink);
    font-family: var(--font-sans);
    font-size: var(--size-body);
    line-height: 1.55;
  }
  h2 {
    margin-block: var(--ui-space-6) var(--ui-space-3);
    font-size: var(--size-h2);
    color: var(--ui-ink-strong);
  }
  h3 {
    margin-block: var(--ui-space-4) var(--ui-space-2);
    font-size: var(--size-body);
    color: var(--ui-ink-strong);
  }
  code { font-family: var(--font-mono); font-size: .92em; }
  a { color: var(--ui-accent); }
  caption {
    padding-block: var(--ui-space-2);
    padding-inline: var(--ui-space-3);
    text-align: start;
    font-size: var(--size-s);
    color: var(--ui-muted);
  }
  :focus-visible { outline: 2px solid var(--ui-accent); outline-offset: 2px; }
}

@layer components {
  /* One page head for every page: where you are, which project, how you got
     in, and the global nav. W2-W7 add rows, not markup (#175 criterion 3). */
  header.bar {
    padding-block: var(--ui-space-5) var(--ui-space-3);
    padding-inline: var(--ui-space-6);
    border-block-end: 1px solid var(--ui-rule);
    background: var(--ui-paper-2);
  }
  header.bar h1 {
    margin-block: var(--ui-space-1) var(--ui-space-3);
    font-size: var(--size-h1);
    color: var(--ui-ink-strong);
  }
  .eyebrow {
    font-size: var(--size-s);
    letter-spacing: .08em;
    text-transform: uppercase;
    color: var(--ui-muted);
  }
  .head-meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--ui-space-2) var(--ui-space-4);
    align-items: baseline;
    margin-block-end: var(--ui-space-3);
    font-size: var(--size-m);
    color: var(--ui-muted);
  }
  .head-meta a { text-decoration: none; }
  /* Skip link: visually hidden until it takes focus, then a fixed banner at the
     top-left so the rest of the page does not shift (#81 M3 accessibility pass). */
  .skip-link {
    position: absolute;
    inset-block-start: calc(-1 * var(--ui-space-6));
    inset-inline-start: var(--ui-space-3);
    z-index: 10;
    padding-block: var(--ui-space-2);
    padding-inline: var(--ui-space-3);
    border-radius: var(--ui-radius-ctl);
    background: var(--ui-surface);
    color: var(--ui-ink);
    text-decoration: none;
  }
  .skip-link:focus-visible { inset-block-start: var(--ui-space-3); }
  nav {
    display: flex;
    flex-wrap: wrap;
    gap: var(--ui-space-2);
  }
  nav a {
    padding-block: var(--ui-space-2);
    padding-inline: var(--ui-space-3);
    border: 1px solid var(--ui-rule);
    border-radius: 999px;
    color: var(--ui-ink);
    text-decoration: none;
    background: var(--ui-surface);
  }
  nav a[aria-current="page"] { border-color: var(--ui-accent); color: var(--ui-accent); }
  main {
    max-inline-size: var(--ui-measure);
    margin-inline: auto;
    padding-block: var(--ui-space-5) var(--ui-space-6);
    padding-inline: var(--ui-space-6);
  }
  main:focus-visible { outline: none; }
  footer {
    max-inline-size: var(--ui-measure);
    margin-inline: auto;
    padding-block-end: var(--ui-space-6);
    padding-inline: var(--ui-space-6);
  }
  dl.kv {
    display: grid;
    grid-template-columns: minmax(140px, max-content) minmax(0, 1fr);
    gap: var(--ui-space-2) var(--ui-space-4);
    padding: var(--ui-space-4);
    border: 1px solid var(--ui-rule);
    border-radius: var(--ui-radius-card);
    background: var(--ui-surface);
  }
  dl.kv dt { color: var(--ui-muted); font-size: var(--size-m); }
  dl.kv dd { overflow-wrap: anywhere; }
  table {
    inline-size: 100%;
    border-collapse: collapse;
    border: 1px solid var(--ui-rule);
    border-radius: var(--ui-radius-card);
    background: var(--ui-surface);
    font-size: 14px;
  }
  th, td {
    padding-block: var(--ui-space-2);
    padding-inline: var(--ui-space-3);
    border-block-end: 1px solid var(--ui-rule);
    text-align: start;
    vertical-align: top;
    overflow-wrap: anywhere;
  }
  th { color: var(--ui-muted); font-size: var(--size-s); letter-spacing: .04em; }
  tbody tr:last-child td { border-block-end: 0; }
  section.notices, p.notices {
    margin-block: var(--ui-space-3);
    padding: var(--ui-space-3) var(--ui-space-4);
    border: 1px solid var(--ui-warn);
    border-radius: var(--ui-radius-card);
    background: var(--ui-surface);
  }
  /* The paragraph form of the same box (#175 r2): five modules print a
     one-line notice as a paragraph rather than a section, and a section-only
     selector never reached them, so those alerts rendered as bare text. */
  section.notices h2 { margin: 0 0 var(--ui-space-2); font-size: 14px; color: var(--ui-warn); }
  section.notices ul { margin: 0; padding-inline-start: var(--ui-space-5); }
  /* A refused read (#148): "could not read" must not look like "read, and it was
     empty". Same shape as .notices, different colour and a role="alert" in the
     markup, so the difference survives a monochrome print and a screen reader. */
  section.error {
    margin-block: var(--ui-space-3);
    padding: var(--ui-space-3) var(--ui-space-4);
    border: 2px solid var(--ui-bad);
    border-radius: var(--ui-radius-card);
    background: var(--ui-surface);
  }
  section.error h2 { margin: 0 0 var(--ui-space-2); font-size: 14px; color: var(--ui-bad); }
  section.error ul { margin: 0; padding-inline-start: var(--ui-space-5); }
  section.error p { margin-block-start: var(--ui-space-2); }
  /* Verdict colour per block (#150 C1-C4). The word inside the heading is the
     primary carrier; these classes only reinforce it. `--ok` is deliberately the
     ordinary ink: a healthy engine must not look like an alert. */
  section.block {
    margin-block: var(--ui-space-4);
    padding: var(--ui-space-3) var(--ui-space-4);
    border: 1px solid var(--ui-rule);
    border-inline-start-width: 4px;
    border-radius: var(--ui-radius-card);
    background: var(--ui-surface);
  }
  section.block h2 { margin: 0 0 var(--ui-space-2); }
  section.block.state--ok { border-inline-start-color: var(--ui-rule); }
  section.block.state--warn { border-inline-start-color: var(--ui-warn); }
  section.block.state--warn h2 { color: var(--ui-warn); }
  section.block.state--bad { border: 2px solid var(--ui-bad); border-inline-start-width: 6px; }
  section.block.state--bad h2 { color: var(--ui-bad); }
  /* 「未读到」 is red, not grey: an unreadable file leaves the block saying
     nothing, and a muted note is how a page teaches a reader to scroll past it. */
  section.block.state--unknown { border: 2px solid var(--ui-bad); border-inline-start-width: 6px; }
  section.block.state--unknown h2 { color: var(--ui-bad); }
  /* The bare-badge form: a span, not a block, so the block rules above never
     reached it and the badges rendered as plain text. Three states, because the
     configuration page's per-field marker uses the warn one while only the audit
     page uses the other two — a warn badge with no rule is invisible on the one
     page that prints it on every writable field.
     No UI-facing word appears in this comment on purpose: the page inlines this
     sheet, so a word written here becomes page text, and
     `tests/test_iss153_audit.py` asserts on the absence of one such word. */
  span.state--ok { color: var(--ui-ok); font-weight: 600; }
  span.state--warn { color: var(--ui-warn); font-weight: 600; }
  span.state--bad { color: var(--ui-bad); font-weight: 600; }
  form.token {
    display: flex;
    flex-wrap: wrap;
    gap: var(--ui-space-3);
    align-items: end;
    padding: var(--ui-space-4);
    border: 1px solid var(--ui-rule);
    border-radius: var(--ui-radius-card);
    background: var(--ui-surface);
  }
  form.token label { flex: 1 1 100%; font-size: var(--size-m); color: var(--ui-muted); }
  form.token input {
    flex: 1 1 240px;
    padding-block: var(--ui-space-2);
    padding-inline: var(--ui-space-3);
    border: 1px solid var(--ui-rule);
    border-radius: var(--ui-radius-ctl);
    background: var(--ui-paper);
    color: var(--ui-ink);
    font: inherit;
  }
  form.token button, .grid button {
    padding-block: var(--ui-space-2);
    padding-inline: var(--ui-space-4);
    border: 1px solid var(--ui-accent);
    border-radius: var(--ui-radius-ctl);
    background: var(--ui-accent);
    color: var(--ui-on-accent);
    font: inherit;
    cursor: pointer;
  }
  /* The configuration form (#151): label above its control, one pair per row.
     Undefined until #175, so /config/write rendered bare browser controls. */
  .grid {
    display: grid;
    grid-template-columns: minmax(140px, max-content) minmax(0, 1fr);
    gap: var(--ui-space-2) var(--ui-space-4);
    align-items: center;
    margin-block: var(--ui-space-3);
  }
  .grid label { font-size: var(--size-m); color: var(--ui-muted); }
  .grid input {
    inline-size: 100%;
    padding-block: var(--ui-space-2);
    padding-inline: var(--ui-space-3);
    border: 1px solid var(--ui-rule);
    border-radius: var(--ui-radius-ctl);
    background: var(--ui-paper);
    color: var(--ui-ink);
    font: inherit;
  }
  /* Three small labels, one per kind of fact: a count, an operation tag, and how
     old a row is. All three were used before they were styled. */
  .chip {
    display: inline-block;
    margin-inline-start: var(--ui-space-2);
    padding-block: var(--ui-space-1);
    padding-inline: var(--ui-space-2);
    border-radius: 999px;
    background: var(--ui-paper-2);
    color: var(--ui-muted);
    font-size: var(--size-s);
    font-weight: 400;
  }
  .tag {
    margin-inline-start: var(--ui-space-2);
    padding-block: var(--ui-space-1);
    padding-inline: var(--ui-space-2);
    border: 1px solid var(--ui-rule);
    border-radius: var(--ui-radius-ctl);
    color: var(--ui-muted);
    font-size: var(--size-s);
    font-weight: 400;
  }
  .expiry { font-size: var(--size-s); color: var(--ui-muted); }
  .expiry--fresh { color: var(--ui-ink); }
  .expiry--stale { color: var(--ui-warn); }
  .expiry--unknown { color: var(--ui-muted); }
  /* The questionnaire's answer form (#181): one option per row, the boxed
     free-text field, and the row that holds the button. The option's control
     sits beside its label, so the row is a flex line rather than a grid. */
  .options { margin-block: var(--ui-space-3); }
  .option {
    display: flex;
    flex-wrap: wrap;
    gap: var(--ui-space-2);
    align-items: baseline;
    padding-block: var(--ui-space-2);
  }
  .option label { font-size: var(--size-m); }
  .supplement { margin-block: var(--ui-space-3); }
  .supplement label { font-size: var(--size-m); color: var(--ui-muted); }
  .supplement textarea {
    inline-size: 100%;
    padding-block: var(--ui-space-2);
    padding-inline: var(--ui-space-3);
    border: 1px solid var(--ui-rule);
    border-radius: var(--ui-radius-ctl);
    background: var(--ui-paper);
    color: var(--ui-ink);
    font: inherit;
  }
  .submit-row { margin-block-start: var(--ui-space-3); }
  pre.answer {
    padding: var(--ui-space-3);
    border: 1px solid var(--ui-rule);
    border-radius: var(--ui-radius-card);
    background: var(--ui-paper-2);
    white-space: pre-wrap;
    font: inherit;
  }
}

@layer utilities {
  .hint { color: var(--ui-muted); font-size: var(--size-m); }
  .empty {
    padding: var(--ui-space-3);
    border: 1px dashed var(--ui-rule);
    border-radius: var(--ui-radius-card);
    color: var(--ui-muted);
    font-size: var(--size-m);
  }
  .state { font-weight: 400; font-size: var(--size-m); }
  .muted { color: var(--ui-muted); }
  .none { color: var(--ui-muted); font-style: italic; }
}
"""

#: What a page inserts: the tokens, then the rules.
STYLE = TOKENS + _RULES

__all__ = ["STYLE"]
