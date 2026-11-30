"""Where the two project sources live, and how a conflict is described (#151).

Why this module exists
----------------------
判据 12 refuses a D-group write when ``allowlist.json`` and ``gh_projects.json``
disagree about a repository, and the first version of that check was wrong twice
over (QA P0-1, P0-2):

* it lived beside the **project table's** operations, so only one of the three
  called it;
* it read ``<root>/gh_projects.json``, while the CLI's reader
  (:func:`super_agent.issue_cli._projects_path`) resolves the declared
  ``github.projects_file``, then the checkout's ``config/``, then a variable.

So the *locations* are their own subject: :func:`registration_paths` returns
every candidate that exists, :func:`project_problems` compares them against the
table, and the operations cannot forget the gate because they call
:func:`super_agent.workbench_config_projects.precheck`, which calls this.

Nothing here writes.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .workbench_config_plan import rooted

#: The registration file's name. Not a path: it is found by the reader's rule.
GH_PROJECTS_NAME = "gh_projects.json"

#: Where the reader lands when nothing declares a file. A literal, so this module
#: does not import the CLI (which imports half the package); the case that pins
#: the two together is ``test_p0_2_*`` in the #151 suite.
CHECKOUT_PROJECTS = ("config", GH_PROJECTS_NAME)

#: The variable the reader honours above the document.
PROJECTS_ENV = "SAFKC_PROJECTS_FILE"


def registration_paths(root, doc: dict, *, env=None) -> list[Path]:
    """Every place a ``gh_projects.json`` may live, existing ones only.

    The reader (:func:`super_agent.issue_cli._projects_path`) resolves **one**
    file: ``--projects-file``, then ``$SAFKC_PROJECTS_FILE``, then the document's
    ``github.projects_file``, then ``<checkout>/config/gh_projects.json``. A write
    path that looked at exactly one of those answered "no conflict" for every
    layout but its own (QA P0-2: the live checkout keeps the file, the first
    version read ``<root>/gh_projects.json``).

    So this returns **all** the candidates that exist and lets the caller compare
    against each: two project sources must agree whichever file the operator is
    actually maintaining. Ordered from most specific to the reader's fallback.
    """
    from . import config_paths

    environ = os.environ if env is None else env
    ordered: list[Path] = []
    for raw in (str(environ.get(PROJECTS_ENV) or "").strip(),):
        if raw:
            ordered.append(anchored(raw, root))
    github = (doc.get("github") or {}) if isinstance(doc, dict) else {}
    declared = config_paths.declared(github.get("projects_file"))
    if declared:
        ordered.append(anchored(declared, root))
    # The two layouts a deployment actually uses: beside the root (a checkout
    # whose workbench is the checkout itself) and in its ``config/`` directory.
    ordered.append(rooted(root, GH_PROJECTS_NAME))
    ordered.append(Path(root).joinpath(*CHECKOUT_PROJECTS))
    ordered.append(_checkout().joinpath(*CHECKOUT_PROJECTS))
    out: list[Path] = []
    for path in ordered:
        try:
            key = str(path.resolve())
        except OSError:
            key = str(path)
        if any(str(existing) == key for existing in out):
            continue
        if path.is_file():
            out.append(path)
    return out


def anchored(raw: str, root) -> Path:
    """A declared path: absolute used as written, relative anchored at the root."""
    candidate = Path(os.path.expanduser(raw))
    return candidate if candidate.is_absolute() else rooted(root, raw)


def _checkout() -> Path:
    """This package's checkout root — the reader's fallback anchor."""
    return Path(__file__).resolve().parents[1]


def project_problems(root, table: dict, doc: dict, *, env=None) -> list[str]:
    """Two project sources that disagree, spelled out (判据 12).

    Ruling A（甲）: ``allowlist.json`` is the only project truth and
    ``gh_projects.json`` is the **Issue channel** registration — a different
    fact with a confusingly similar name. They are allowed to differ in
    membership (not every Issue channel needs scheduling, and every scheduled
    project needs a channel). They may not disagree about a repository: the same
    short name pointing at two repositories means a write has two answers about
    which repo it is editing.
    """
    listed = (table.get("projects") or {}) if isinstance(table, dict) else {}
    problems: list[str] = []
    for registration in registration_paths(root, doc, env=env):
        try:
            raw = json.loads(registration.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problems.append(f"{registration} 读不出：{type(exc).__name__}: {exc}")
            continue
        rows = raw.get("projects") if isinstance(raw, dict) else None
        if not isinstance(rows, dict):
            problems.append(f"{registration} 没有 projects 表（或不是对象）")
            continue
        for name, repo in sorted(rows.items()):
            entry = listed.get(name)
            if not isinstance(entry, dict):
                continue
            mine = str(entry.get("repo") or "")
            if str(repo) and mine and str(repo).lower() != mine.lower():
                problems.append(
                    f"{name}：allowlist 写 {mine}，{registration.name} 写 {repo}"
                    f"（{registration}）")
    return problems


__all__ = ["CHECKOUT_PROJECTS", "GH_PROJECTS_NAME", "PROJECTS_ENV", "anchored",
           "project_problems", "registration_paths"]
