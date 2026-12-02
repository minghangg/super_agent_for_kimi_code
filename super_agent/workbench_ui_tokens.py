"""One token source for the pages this service and the questionnaire render (#175).

Why this module exists
----------------------
Two stylesheets served this machine from separate ``:root`` blocks —
``workbench_ui_style`` with 17 ``--ui-*`` literals and ``at_style`` with 16, of
which 14 were the same name whose value had already been copied by hand. A
palette decision had two places to drift, neither of them declared its cascade
order, and neither could say which of its two colours was the one a dark page
needed.

The shape follows ``reporter_style`` — the newest and clearest of the three:

* **five cascade layers**, declared once here and imported by every stylesheet,
  so "a component rule beats a base rule" is declared order rather than an
  accident of where the rule sits;
* **three token tiers** — literals, then semantic names, then component names; a
  tier may only reference the tier above it.

And it borrows one idea from codebuddy2Api's ``theme.scss``: **one ``--hue``
number drives the whole palette**. Re-colouring the workbench is editing that
number, not seventeen literals. ``--hue-warn`` and ``--hue-bad`` are separate on
purpose: a warning that is only "the accent, darker" stops reading as a warning.

What is deliberately **not** unified here: the spacing scale. The workbench's
steps are a 4/8/12/16/20/24 px ladder and the Reporter's are a 4/8/12/16/24/32 px
rem ladder; folding one into the other would resize every page, which is a layout
change this order is not. The colour and type vocabulary is one; the geometry of
a page is still that page's.

The token block is inserted as a **value** into a ``<style>`` element, so it needs
no escaping and must not contain a format brace.
"""
from __future__ import annotations

#: The cascade order every stylesheet in this repository uses. Declared once, so
#: two stylesheets cannot disagree about which layer wins.
LAYERS = "@layer reset, base, theme, components, utilities;\n"

#: Tier 1 — literals. The only place a hue, a font stack or a type size is
#: written down.
LITERALS = """    /* tier 1 — literals: the only place a value is written */
    --hue: 205;
    --hue-warn: 35;
    --hue-bad: 356;
    --hue-ok: 152;
    --font-sans: system-ui, -apple-system, "Segoe UI", "PingFang SC",
                 "Microsoft YaHei", sans-serif;
    --font-mono: ui-monospace, "Cascadia Mono", SFMono-Regular, Consolas,
                 monospace;
    --font-serif: Georgia, "Songti SC", "SimSun", serif;
    --size-body: 15px;
    --size-h1: 22px;
    --size-h2: 17px;
    --size-s: 12px;
    --size-m: 13px;
"""

#: Tier 2 — semantic: what a colour *is*, never where it is used.
SEMANTIC = """    /* tier 2 — semantic: what a colour means, never where it is used */
    --ui-paper:      hsl(var(--hue) 32% 96.5%);
    --ui-paper-2:    hsl(var(--hue) 26% 92%);
    --ui-surface:    hsl(var(--hue) 40% 100%);
    --ui-ink:        hsl(var(--hue) 22% 16%);
    --ui-ink-strong: hsl(var(--hue) 28% 8%);
    --ui-muted:      hsl(var(--hue) 12% 38%);
    --ui-rule:       hsl(var(--hue) 18% 18% / .14);
    --ui-accent:     hsl(var(--hue) 42% 38%);
    --ui-on-accent:  hsl(var(--hue) 40% 100%);
    --ui-warn:       hsl(var(--hue-warn) 88% 30%);
    --ui-bad:        hsl(var(--hue-bad) 82% 38%);
    --ui-ok:         hsl(var(--hue-ok) 42% 28%);
"""

#: Tier 3 — component: geometry. Kept as literals rather than derived from tier 2
#: because these are *sizes*, and a page that silently grew by a radius is a
#: layout change wearing a refactor's clothes.
COMPONENT = """    /* tier 3 — component: geometry */
    --ui-radius-card:  10px;
    --ui-radius-ctl:   6px;
    --ui-space-1:      4px;
    --ui-space-2:      8px;
    --ui-space-3:      12px;
    --ui-space-4:      16px;
    --ui-space-5:      20px;
    --ui-space-6:      24px;
    --ui-measure:      1080px;
    --ui-measure-read: 44rem;
"""

#: The dark palette. Every semantic colour is listed: a name left out keeps its
#: light value on a dark page, which is exactly what ``test_at_serve_page`` §P8b
#: pins by refusing the one token a previous pass left out (``--ui-soft``).
#:
#: ``--ui-accent`` is *lighter* here, not darker: the light accent is a deep blue
#: that measures under 3:1 on a dark surface, and an accent nobody can read is a
#: link nobody can follow.
DARK = """    --ui-paper:      hsl(var(--hue) 20% 10%);
    --ui-paper-2:    hsl(var(--hue) 18% 14%);
    --ui-surface:    hsl(var(--hue) 16% 16%);
    --ui-ink:        hsl(var(--hue) 14% 90%);
    --ui-ink-strong: hsl(var(--hue) 18% 96%);
    --ui-muted:      hsl(var(--hue) 8% 66%);
    --ui-rule:       hsl(var(--hue) 20% 90% / .18);
    --ui-accent:     hsl(var(--hue) 70% 78%);
    --ui-on-accent:  hsl(var(--hue) 30% 12%);
    --ui-warn:       hsl(var(--hue-warn) 90% 72%);
    --ui-bad:        hsl(var(--hue-bad) 90% 76%);
    --ui-ok:         hsl(var(--hue-ok) 58% 72%);
"""

#: The theme layer, complete. One string so the two stylesheets that import it
#: cannot disagree about the layer order, the literal tier, or the dark override.
TOKENS = f"""{LAYERS}
@layer theme {{
  :root {{
    color-scheme: light dark;

{LITERALS}
{SEMANTIC}
{COMPONENT}  }}

  @media (prefers-color-scheme: dark) {{
    :root {{
{DARK}    }}
  }}
}}
"""

__all__ = ["COMPONENT", "DARK", "LAYERS", "LITERALS", "SEMANTIC", "TOKENS"]
