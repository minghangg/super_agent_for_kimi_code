"""Where the shipped ``rules/`` and ``scripts/`` trees are, and whether they are intact.

Two shapes, one answer
----------------------
The same package is read from two places:

* **source checkout** -- ``<repo>/rules`` and ``<repo>/scripts``, next to the
  ``super_agent/`` directory. That is what a developer runs and what the tests
  read;
* **installed wheel** -- the same trees installed beside the package, which is
  where ``Path(__file__).parents[1]`` already pointed before this module existed
  (``agent_config.CHECKOUT`` and ``charters.baseline_root`` both use it).

The layout is deliberately unchanged: the wheel puts ``rules/`` and ``scripts/``
*next to* the ``super_agent`` package, so one resolution rule answers both
shapes and the ``parents[1]`` convention stays valid. This module exists so that
"is this tree present" is asked in one place and answered loudly when it is not.

Why "missing" must raise here
-----------------------------
A wheel without ``rules/charters/worker.md`` still imports, still starts, and
creates a session that never read its charter -- the 2026-11-16 failure
(``charters.CharterMissing`` documents it). The difference between "the
deployment configured no supplement" (normal) and "the install is incomplete"
(fatal) is not visible from a missing file alone, so :func:`require` is explicit:
the caller that needs a layer asks for it and gets :class:`InstallIncomplete`
with the path and the reason.

``SAFKC_CHECKOUT`` is a **development override** only. It exists so a developer
can point a process at a checkout while running an installed wheel; it is not a
requirement, and nothing here refuses to start without it. The P0-2 defect was
the opposite assumption -- the start templates demanded ``./super_agent`` in the
current directory, so an installed wheel could not start from any other cwd.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import platform_parts

#: Override for a developer pointing an installed wheel at a checkout. A
#: **development** convenience, never a requirement: the installed copy is the
#: answer when this is unset.
CHECKOUT_ENV = "SAFKC_CHECKOUT"

#: The two trees this package ships beside itself. Named once, so a third one is
#: a change here rather than a second guess in a caller.
RULES = "rules"
SCRIPTS = "scripts"

#: Relative location of each launch template inside ``scripts/``. The two are a
#: pair (``start_launcher.ps1`` documents that its parameter set matches the
#: ``.sh`` twin line by line), so they are listed together.
LAUNCH_TEMPLATES = {
    "windows": Path(SCRIPTS) / "windows" / "start_launcher.ps1",
    "linux": Path(SCRIPTS) / "linux" / "start_launcher.sh",
}

#: The one charter whose absence means "this install cannot create a session".
#: Checked by :func:`require` as the representative file; every other baseline
#: charter is found through :func:`charters.baseline_root`.
REQUIRED_CHARTER = Path(RULES) / "charters" / "worker.md"


class InstallIncomplete(RuntimeError):
    """A resource the package needs is not where its own layout says it is.

    A ``RuntimeError`` because it is an install fault, not a caller mistake: the
    wheel is broken, and no configuration can make the missing file appear. The
    message names the path and what was expected there, so the reader does not
    have to guess which of the two roots was tried.
    """

    def __init__(self, message: str, *, path: str = "", kind: str = ""):
        super().__init__(message)
        self.path = path
        self.kind = kind


def _override() -> Path | None:
    """``$SAFKC_CHECKOUT`` as a path, or ``None`` when unset/blank."""
    raw = (os.environ.get(CHECKOUT_ENV) or "").strip()
    if not raw:
        return None
    return Path(os.path.expanduser(raw)).resolve()


def installed_root() -> Path:
    """The directory this package was installed into (``<site>/`` for a wheel).

    ``parents[1]`` is the pre-existing convention (``agent_config.CHECKOUT``,
    ``charters.baseline_root``): ``super_agent/__init__.py`` is one level below
    it. Kept as one expression so the two cannot drift.
    """
    return Path(__file__).resolve().parents[1]


def root() -> Path:
    """The tree holding ``rules/`` and ``scripts/``: override, else installed.

    The override is **not** validated here -- a developer who names a checkout
    with no ``rules/`` should see that in the answer, not have it silently
    replaced by the installed copy.
    """
    override = _override()
    return override if override is not None else installed_root()


def rules_root() -> Path:
    """``<root>/rules``, whether or not it exists."""
    return root() / RULES


def scripts_root() -> Path:
    """``<root>/scripts``, whether or not it exists."""
    return root() / SCRIPTS


def exists(relative) -> bool:
    """True when ``relative`` (a ``Path`` or string) is a file under :func:`root`."""
    return (root() / Path(str(relative))).is_file()


def require(relative, *, kind: str = "resource") -> Path:
    """The absolute path of ``relative``; :class:`InstallIncomplete` if absent.

    ``kind`` labels the fault in the message (``"charter"``, ``"launcher
    template"``), because "install damaged" alone does not tell a reader which
    half of the distribution is wrong.
    """
    path = root() / Path(str(relative))
    if not path.is_file():
        raise InstallIncomplete(
            f"安装损坏：缺少 {kind} {path}（{root()} 下没有这个文件；"
            f"wheel 应随包分发 rules/ 与 scripts/）",
            path=str(path), kind=kind)
    return path


def require_charter(name: str = "worker.md") -> Path:
    """One baseline charter file, by leaf name; :class:`InstallIncomplete` if absent."""
    return require(Path(RULES) / "charters" / name, kind="charter")


def launch_template(platform: str | None = None) -> Path:
    """The launcher template for ``platform`` (``windows``/``linux``), or the pair.

    ``platform`` omitted means "this platform"; an unknown name is a caller
    mistake and raises :class:`ValueError` rather than guessing a template.
    """
    if platform is None:
        platform = "windows" if platform_parts.is_windows() else "linux"
    rel = LAUNCH_TEMPLATES.get(platform)
    if rel is None:
        raise ValueError(
            f"未知平台 {platform!r}；可选：{', '.join(sorted(LAUNCH_TEMPLATES))}")
    return require(rel, kind="launcher template")


def health() -> dict:
    """A report of what is present, for ``doctor`` and the acceptance checks.

    Read-only and non-raising: a reporter that dies on the fault it describes is
    worse than the fault. ``ok`` is the conjunction of the required pieces, and
    ``problems`` names each missing one with the path it expected.
    """
    base = root()
    problems: list[str] = []
    for rel, kind in ((REQUIRED_CHARTER, "charter"),
                      (LAUNCH_TEMPLATES["windows"], "launcher template"),
                      (LAUNCH_TEMPLATES["linux"], "launcher template")):
        if not (base / rel).is_file():
            problems.append(f"{kind}: {base / rel}")
    return {"root": str(base), "source": "override" if _override() else "installed",
            "rules": str(rules_root()), "scripts": str(scripts_root()),
            "ok": not problems, "problems": problems}


def version_line() -> str:
    """The version field for the start templates (#214).

    A wheel has no ``.git``, so the commit is not available -- and the honest
    answer names *why* instead of printing a bare ``unknown`` that reads the same
    as a broken checkout. The probe lives in ``engine_parts.probes`` so the
    launcher's health record and this line cannot disagree.
    """
    from .engine_parts import probes

    commit, _dirty = probes.code_version()
    if commit:
        return commit
    return f"unknown ({probes.head_problem()})"


def main(argv=None) -> int:
    """``python -m super_agent.package_resources``: the checks the start scripts run.

    Two one-word flags, because the start templates are shells: quoting a Python
    snippet inside ``PowerShell`` or ``bash`` is where the two twins drift apart.
    A flag answers with an exit code and lines of text, which both can read.

    **Everything goes to stdout, including the failure lines.** The templates
    call this from a shell, and Windows PowerShell 5.1 turns a native program's
    stderr into a terminating ``NativeCommandError`` record that cannot be
    captured reliably (measured: `2>file` produced an empty file). One stream,
    one exit code, no dialect.

    Exit codes: ``0`` healthy / printed, ``1`` the install is incomplete, ``2``
    bad usage.
    """
    import argparse
    import json

    ap = argparse.ArgumentParser(prog="super_agent.package_resources")
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true",
                       help="exit 0 when rules/ and scripts/ are intact")
    group.add_argument("--version", action="store_true",
                       help="print the version field for the start templates")
    group.add_argument("--json", action="store_true", help="print health() as JSON")
    args = ap.parse_args(argv)

    if args.version:
        print(version_line())
        return 0
    report = health()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=1))
        return 0 if report["ok"] else 1
    if report["ok"]:
        print(f"ok {report['root']} ({report['source']})")
        return 0
    for problem in report["problems"]:
        print(f"安装损坏：缺少 {problem}")
    return 1


__all__ = [
    "CHECKOUT_ENV",
    "InstallIncomplete",
    "LAUNCH_TEMPLATES",
    "REQUIRED_CHARTER",
    "RULES",
    "SCRIPTS",
    "exists",
    "health",
    "installed_root",
    "launch_template",
    "main",
    "require",
    "require_charter",
    "root",
    "rules_root",
    "scripts_root",
    "version_line",
]


if __name__ == "__main__":
    raise SystemExit(main())
