"""The workbench page's stylesheet, as one constant.

Separated from :mod:`workbench_ui_page` for the reason :mod:`at_style` is
separated from :mod:`at_page`: markup and tokens change on different days, and a
stylesheet edit deserves a one-file diff. The page inserts this string as a
value, so it needs no escaping and must not contain a format brace.
"""

STYLE = """
:root {
  color-scheme: light dark;

  --ui-paper:      #f6f5f1;
  --ui-paper-2:    #eceae4;
  --ui-surface:    #ffffff;
  --ui-ink:        #1d2433;
  --ui-ink-strong: #0b0f19;
  --ui-muted:      #4a5568;
  --ui-rule:       rgba(29, 36, 51, .12);
  --ui-accent:     #2f54eb;
  --ui-warn:       #8a4b00;
  --ui-bad:        #a8071a;

  --ui-radius:     10px;
  --ui-space-1:    4px;
  --ui-space-2:    8px;
  --ui-space-3:    12px;
  --ui-space-4:    16px;
  --ui-space-5:    20px;
  --ui-space-6:    24px;
}
@media (prefers-color-scheme: dark) {
  :root {
    --ui-paper:      #1a1a1a;
    --ui-paper-2:    #222222;
    --ui-surface:    #232323;
    --ui-ink:        #e8e6e3;
    --ui-ink-strong: #f4f2ef;
    --ui-muted:      #a9a6a1;
    --ui-rule:       rgba(232, 230, 227, .16);
    --ui-accent:     #7b93ff;
    --ui-warn:       #ffc477;
    --ui-bad:        #ff7875;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--ui-paper);
  color: var(--ui-ink);
  font: 15px/1.55 ui-sans-serif, system-ui, "Segoe UI", "Microsoft YaHei", sans-serif;
}
header.bar {
  padding: var(--ui-space-5) var(--ui-space-6) var(--ui-space-3);
  border-bottom: 1px solid var(--ui-rule);
  background: var(--ui-paper-2);
}
header.bar h1 { margin: var(--ui-space-1) 0 var(--ui-space-3); font-size: 22px; }
.eyebrow {
  margin: 0;
  font-size: 12px;
  letter-spacing: .08em;
  text-transform: uppercase;
  color: var(--ui-muted);
}
/* Skip link: visually hidden until it takes focus, then a fixed banner at the
   top-left so the rest of the page does not shift (#81 M3 accessibility pass). */
.skip-link {
  position: absolute;
  left: var(--ui-space-3);
  top: calc(-1 * var(--ui-space-6));
  z-index: 10;
  padding: var(--ui-space-2) var(--ui-space-3);
  border-radius: 6px;
  background: var(--ui-surface);
  color: var(--ui-ink);
  text-decoration: none;
}
.skip-link:focus-visible {
  top: var(--ui-space-3);
  outline: 2px solid var(--ui-accent);
  outline-offset: 2px;
}
main:focus-visible { outline: none; }
caption {
  padding: var(--ui-space-2) var(--ui-space-3);
  text-align: left;
  font-size: 12px;
  color: var(--ui-muted);
}
nav { display: flex; flex-wrap: wrap; gap: var(--ui-space-2); }nav a {
  padding: var(--ui-space-2) var(--ui-space-3);
  border: 1px solid var(--ui-rule);
  border-radius: 999px;
  color: var(--ui-ink);
  text-decoration: none;
  background: var(--ui-surface);
}
nav a[aria-current="page"] { border-color: var(--ui-accent); color: var(--ui-accent); }
nav a:focus-visible,
form.token input:focus-visible,
form.token button:focus-visible {
  outline: 2px solid var(--ui-accent);
  outline-offset: 2px;
}
main {
  max-width: 1080px;
  margin: 0 auto;
  padding: var(--ui-space-5) var(--ui-space-6) var(--ui-space-6);
}
h2 {
  margin: var(--ui-space-6) 0 var(--ui-space-3);
  font-size: 17px;
  color: var(--ui-ink-strong);
}
dl.kv {
  display: grid;
  grid-template-columns: minmax(140px, max-content) 1fr;
  gap: var(--ui-space-2) var(--ui-space-4);
  margin: 0;
  padding: var(--ui-space-4);
  border: 1px solid var(--ui-rule);
  border-radius: var(--ui-radius);
  background: var(--ui-surface);
}
dl.kv dt { color: var(--ui-muted); font-size: 13px; }
dl.kv dd { margin: 0; overflow-wrap: anywhere; }
table {
  width: 100%;
  border-collapse: collapse;
  border: 1px solid var(--ui-rule);
  border-radius: var(--ui-radius);
  background: var(--ui-surface);
  font-size: 14px;
}
th, td {
  padding: var(--ui-space-2) var(--ui-space-3);
  border-bottom: 1px solid var(--ui-rule);
  text-align: left;
  vertical-align: top;
  overflow-wrap: anywhere;
}
th { color: var(--ui-muted); font-size: 12px; letter-spacing: .04em; }
tbody tr:last-child td { border-bottom: 0; }
section.notices {
  margin: var(--ui-space-3) 0;
  padding: var(--ui-space-3) var(--ui-space-4);
  border: 1px solid var(--ui-warn);
  border-radius: var(--ui-radius);
  background: var(--ui-surface);
}
section.notices h2 { margin: 0 0 var(--ui-space-2); font-size: 14px; color: var(--ui-warn); }
section.notices ul { margin: 0; padding-left: var(--ui-space-5); }
/* A refused read (#148): "could not read" must not look like "read, and it was
   empty". Same shape as .notices, different colour and a role="alert" in the
   markup, so the difference survives a monochrome print and a screen reader. */
section.error {
  margin: var(--ui-space-3) 0;
  padding: var(--ui-space-3) var(--ui-space-4);
  border: 2px solid var(--ui-bad);
  border-radius: var(--ui-radius);
  background: var(--ui-surface);
}
section.error h2 { margin: 0 0 var(--ui-space-2); font-size: 14px; color: var(--ui-bad); }
section.error ul { margin: 0; padding-left: var(--ui-space-5); }
section.error p { margin: var(--ui-space-2) 0 0; color: var(--ui-ink); }
td.none { color: var(--ui-muted); font-style: italic; }
/* Verdict colour per block (#150 C1–C4). The word inside the heading is the
   primary carrier; these classes only reinforce it. `--ok` is deliberately the
   ordinary ink: a healthy engine must not look like an alert. */
section.block { margin: var(--ui-space-4) 0; padding: var(--ui-space-3) var(--ui-space-4); border: 1px solid var(--ui-rule); border-left-width: 4px; border-radius: var(--ui-radius); background: var(--ui-surface); }
section.block h2 { margin: 0 0 var(--ui-space-2); }
section.block.state--ok    { border-left-color: var(--ui-rule); }
section.block.state--warn  { border-left-color: var(--ui-warn); }
section.block.state--warn h2  { color: var(--ui-warn); }
section.block.state--bad   { border: 2px solid var(--ui-bad); border-left-width: 6px; }
section.block.state--bad h2   { color: var(--ui-bad); }
/* 「未读到」 is red, not grey: an unreadable file leaves the block saying
   nothing, and a muted note is how a page teaches a reader to scroll past it. */
section.block.state--unknown { border: 2px solid var(--ui-bad); border-left-width: 6px; }
section.block.state--unknown h2 { color: var(--ui-bad); }
.state { font-weight: 400; font-size: 13px; }
.hint, .empty { color: var(--ui-muted); font-size: 13px; }
.empty { padding: var(--ui-space-3); border: 1px dashed var(--ui-rule); border-radius: var(--ui-radius); }
form.token {
  display: flex;
  flex-wrap: wrap;
  gap: var(--ui-space-3);
  align-items: end;
  padding: var(--ui-space-4);
  border: 1px solid var(--ui-rule);
  border-radius: var(--ui-radius);
  background: var(--ui-surface);
}
form.token label { flex: 1 1 100%; font-size: 13px; color: var(--ui-muted); }
form.token input {
  flex: 1 1 240px;
  padding: var(--ui-space-2) var(--ui-space-3);
  border: 1px solid var(--ui-rule);
  border-radius: 6px;
  background: var(--ui-paper);
  color: var(--ui-ink);
  font: inherit;
}
form.token button {
  padding: var(--ui-space-2) var(--ui-space-4);
  border: 1px solid var(--ui-accent);
  border-radius: 6px;
  background: var(--ui-accent);
  color: #ffffff;
  font: inherit;
  cursor: pointer;
}
footer {
  padding: 0 var(--ui-space-6) var(--ui-space-6);
  max-width: 1080px;
  margin: 0 auto;
}
code { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; font-size: .92em; }
a { color: var(--ui-accent); }
"""

__all__ = ["STYLE"]
