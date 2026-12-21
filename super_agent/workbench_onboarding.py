"""The three variables that point a shell at one workbench root (#205).

Why this module exists
----------------------
``init`` used to print one line -- ``set $SAFKC_WORKBENCH`` -- and that is not
enough to make ``doctor`` describe the root it was just built in. A newcomer
followed the line exactly and still saw ``config=…/new_workbench/config/agent.json``
and ``allowlist=…/config/allowlist.json``: two paths in *this checkout*, not in
the root they had just created (measured 2026-12-05). The root only answers
"where is this deployment"; the private file and the allowlist are separate
facts with separate variables, and leaving two of the three out is the bug.

One table, three consumers (``init``'s next-step text, ``doctor``'s WARN,
``scripts/*/start_launcher.*``) so the three cannot disagree. The variable
names are read from the modules that already own them rather than typed twice:
a second copy of ``SAFKC_WORKBENCH`` here would be a second source of truth.

Read-only: nothing in this module writes, and no function raises for a missing
root -- the callers are reporters, and a reporter that dies on the fault it
describes is worse than the fault.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import agent_config, agent_config_keys, workbench_root

#: Root variable. The declaration lives in ``workbench_root``.
ROOT_ENV = workbench_root.WORKBENCH_ENV
#: The private file. ``agent_config`` owns both the name and the default.
CONFIG_ENV = agent_config.ENV_FILE
#: The allowlist. Named by the per-key override table, not by a string here.
ALLOWLIST_ENV = agent_config_keys.ENV["github.allowlist_file"]

#: Relative location of each variable's value inside the root. Kept as one table
#: so ``exports()`` and the start-script template read the same shape.
RELATIVE = {CONFIG_ENV: Path("config") / "agent.json", ALLOWLIST_ENV: Path("allowlist.json")}


def _same(left, right) -> bool:
    """Case-insensitive path equality (Windows is, and NTFS paths are).

    ``normcase`` alone is not enough on a case-sensitive file system, so the
    resolved forms are compared too; a symlinked root then still matches.
    """
    try:
        a = Path(str(left)).expanduser()
        b = Path(str(right)).expanduser()
        if os.path.normcase(str(a.resolve())) == os.path.normcase(str(b.resolve())):
            return True
    except OSError:
        pass
    return os.path.normcase(str(left)) == os.path.normcase(str(right))


def exports(root) -> list[tuple[str, str]]:
    """``[(variable, value)]`` for one root: exactly the three that matter.

    The root itself, the private file under it, and the allowlist under it. An
    allowlist that lives elsewhere is *not* guessed here: a deployment that
    declared ``github.allowlist_file`` overrides this, and ``missing()`` says so
    instead of overriding a deliberate choice.
    """
    base = Path(str(root))
    return [(ROOT_ENV, str(base)),
            (CONFIG_ENV, str(base / RELATIVE[CONFIG_ENV])),
            (ALLOWLIST_ENV, str(base / RELATIVE[ALLOWLIST_ENV]))]


def shell_lines(root, *, powershell: bool = False) -> list[str]:
    """The three variables as copy-paste lines for the caller's shell."""
    table = exports(root)
    if powershell:
        return [f'$env:{name} = "{value}"' for name, value in table]
    return [f"export {name}={value}" for name, value in table]


def _declares_allowlist(doc: dict) -> bool:
    """True when the private file already answers "which allowlist" by itself."""
    github = (doc or {}).get("github") or {}
    value = github.get("allowlist_file") if isinstance(github, dict) else ""
    return bool(str(value or "").strip())


def missing(root, doc: dict | None = None, environ: dict | None = None) -> list[str]:
    """Variables this shell must still export for ``root`` to be the one used.

    Since #P1-1 only the **root** is required: the private file and the
    allowlist now default to ``<root>/config/agent.json`` and
    ``<root>/allowlist.json`` in the loader itself, so exporting them is an
    advanced override, not a step. A deployment that already exports one keeps
    working -- this function only stops nagging about a value that is derived.
    """
    env = os.environ if environ is None else environ
    base = Path(str(root))
    if _same(env.get(ROOT_ENV, ""), base):
        return []
    return [ROOT_ENV]


def next_step(root, doc: dict | None = None) -> str:
    """One sentence the reader can act on, naming only what is still owed.

    When nothing is owed the sentence says what to run next instead of repeating
    a variable the reader already got right.
    """
    owed = missing(root, doc)
    if not owed:
        return "doctor"
    return " ".join(owed)


def resolved_paths(root, *, environ: dict | None = None) -> list[tuple[str, str]]:
    """``[(variable, actual value)]`` for one root, honouring explicit overrides.

    This is what the two start templates consume (#P1-1 requirement 4): they no
    longer spell ``<root>/config/agent.json`` a second time, so the shell cannot
    disagree with the loader about which file is used. An explicit variable is
    kept as given; only an unset one falls back to the value under ``root``.
    """
    env = os.environ if environ is None else environ
    out: list[tuple[str, str]] = []
    for name, fallback in exports(root):
        given = str(env.get(name) or "").strip()
        out.append((name, given or fallback))
    return out


def _main(argv: list[str]) -> int:
    """``python -m super_agent.workbench_onboarding --exports <root>``.

    One line per variable, ``NAME=value``, in the order ``exports`` defines.
    The shell templates ``eval`` these (bash) or assign them (PowerShell), so a
    single public function answers "which file does this root use".
    """
    args = list(argv)
    if not args or args[0] not in ("--exports", "--shell"):
        print("usage: python -m super_agent.workbench_onboarding "
              "--exports <root> | --shell <root>", file=sys.stderr)
        return 2
    mode, rest = args[0], args[1:]
    if not rest:
        print("missing <root>", file=sys.stderr)
        return 2
    root = rest[0]
    table = resolved_paths(root)
    if mode == "--exports":
        for name, value in table:
            print(f"{name}={value}")
        return 0
    for line in shell_lines(root):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
