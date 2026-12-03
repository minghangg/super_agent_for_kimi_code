"""Shared scaffolding for the #180 model-assignment tests.

Why a module and not helpers inside ``test_iss180_model_assign.py``: three page
cases need a workbench on disk (a table, an allowlist with two projects, the
runtime directories) and the test file is already at the 300-logic-line target
(``worker.md`` §3.1). Test scaffolding is not product code, so it lives beside
``iss151_support.py`` and ``iss162_support.py`` rather than inside ``super_agent``.

Every builder returns the temporary directory with its root, so the caller owns
the cleanup: ``addCleanup(tmp.cleanup)`` in ``setUp`` keeps a failing case from
leaking a directory into the next one.
"""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

AGENT = {"schema_version": 1, "paths": {"state_dir": "data"}}

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "alpha": {"repo": "owner/alpha", "cwd": "."},
        "beta": {"repo": "owner/beta", "cwd": "."},
    },
}

TABLE = {
    "schema_version": 2,
    "rotation": [{"model": "cb-deepseek-v4.1-flash", "effort": "high"}],
    "profiles": {"qa": {"model": "global-qa", "effort": "high"}},
}

#: Directories the workbench layout defines. A page reads several of them, and a
#: missing one turns a section into a problem sentence rather than a row.
RUNTIME_DIRS = ("data", "state", "handoff", "archive", "backups", "trash", "auth")


def layout(root: Path) -> Path:
    """Create the minimum tree a page can be inspected on: config, runs, auth."""
    (root / "config").mkdir(parents=True)
    for name in RUNTIME_DIRS:
        (root / name).mkdir()
    (root / "config" / "agent.json").write_text(json.dumps(AGENT), encoding="utf-8")
    (root / "allowlist.json").write_text(json.dumps(ALLOWLIST), encoding="utf-8")
    return root


def root_with_table() -> tuple[Path, TemporaryDirectory]:
    """A workbench whose profile table declares one global role and two projects."""
    tmp = TemporaryDirectory()
    root = layout(Path(tmp.name) / "wb")
    (root / "config" / "model_profiles.json").write_text(
        json.dumps(TABLE), encoding="utf-8")
    return root, tmp


__all__ = ["AGENT", "ALLOWLIST", "RUNTIME_DIRS", "TABLE", "layout",
           "root_with_table"]
