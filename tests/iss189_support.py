"""A workbench two ways — empty, and populated — for the walkthrough matrix (#189).

Why a module and not a fixture inside the case file: the matrix renders **every**
registry row twice, and each rendering needs the same tree, the same allowlist and
the same "is this state populated" switch. Copying that into a ``setUp`` would put
a fixture builder inside a file whose subject is assertions, and the two states
would then be maintained at one call site instead of described in one place.

Why not reuse :func:`iss180_support.layout`: it creates the runtime directories the
*model* cases need (``data``, ``state``, ``handoff``, ``archive``, ``backups``,
``trash``, ``auth``) but not ``rules``. Without ``rules/`` the configuration page's
layer section reads 「两层都未配置」, so the walkthrough would be judging a tree no
deployment has and the rule-layer rows would pass for the wrong reason.

Empty is a real state, not a missing one. The walkthrough asks the same questions
of both, because the failures a screenshot hides are the ones that only appear when
there is nothing to show: a section that renders an empty table, an "unknown" mark
that turns into a blank, a page whose tables lose their captions in the no-data
branch. ``populated`` therefore adds the smallest set of files that makes every
section produce rows, and adds them only there.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from page_support import bind_workbench_env

from super_agent import (
    workbench_ui_project_extra as project_extra,
)
from super_agent import (
    workbench_ui_projects_page as projects_page,
)
from super_agent import (
    workbench_ui_question_page as question_page,
)

#: The document every deployment has. ``state_dir`` and the credential pointer are
#: what the configuration page reads; nothing here is a value that would be wrong
#: to show on a page.
AGENT = {
    "schema_version": 1,
    "paths": {"state_dir": "data"},
    "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"},
    "engine": {"model_profiles_path": ""},
}

#: One project with two issues and every role the project view distinguishes, so
#: 「有数据态」 has a row in each group rather than one group and two absences.
ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "mode": "observe",
                 "creation_mode": "pm_created", "issues": [1, 2],
                 "actions": ["collect"], "roles": ["worker", "qa"],
                 "at_mode": False},
    },
}

#: Directories the layout defines. ``rules`` is here for the reason in the module
#: docstring: the layer section reads it, and a missing one is a different state.
RUNTIME_DIRS = ("data", "state", "handoff", "archive", "backups", "trash", "auth",
                "rules")

#: A healthy snapshot. ``last_loop_at`` is far in the future so the five-minute
#: staleness rule cannot fire on a clock that is merely slow.
HEALTH = {
    "pid": os.getpid(), "mode": "observe",
    "last_loop_at": "2999-01-01T00:00:00Z", "last_successful_action_at": None,
    "active_assignments": 1, "degraded": False, "last_error": "", "running": True,
    "phase": "running", "started_at": "2999-01-01T00:00:00Z",
    "code_commit": "abc1234", "worktree_dirty": False, "bus_last_error": "",
}

#: The engine's ledger tables. ``assignments`` is what the project view counts;
#: ``routes`` is what the timeline lists — one entry each, because a populated
#: state that yields a problem sentence in one section is only half populated.
LEDGER = {
    "version": 1,
    "routes": {
        "owner/demo#1": {"target_role": "worker", "state": "dispatched",
                         "updated_at": "2026-12-01T08:00:00+00:00"},
    },
    "assignments": {
        "asg_1_worker_1": {
            "id": "asg_1_worker_1", "thread": "owner/demo#1", "issue": 1,
            "role": "worker",
            "sid": "session_00000000-0000-0000-0000-000000000000",
            "session_key": "wk-demo-1", "status": "working",
            "input_comment_id": None, "delivery_comment_id": None,
            "delivery_cids": [], "delivery_marker": "", "matched_by": "",
            "created_at": "2026-12-01T08:00:00+00:00",
            "updated_at": "2026-12-01T08:00:00+00:00",
            "archived_at": "", "tombstone": {},
        },
    },
}

#: Two rule files, one per configurable layer, so the layer section prints file
#: names instead of two 「（未配置）」 rows.
LAYER_FILES = {"rules-workbench": "worker.md", "rules-project": "worker.md"}

#: One question on disk: the AT page's list and its detail both read this.
QUESTION = {
    "id": "abc123def456", "thread": "owner/demo#2", "issue": 2, "comment_id": 9100,
    "sid": "at-demo-1", "question": "先做 A 还是 B？", "answer": "",
    "status": "pending", "submitted": False,
    "created_at": "2026-12-01T08:00:00+00:00",
    "binding_keys": ["owner/demo#2"],
}


def _json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def build(*, populated: bool = False) -> tuple[Path, TemporaryDirectory]:
    """A scratch workbench in the requested state; the caller cleans up.

    The returned ``TemporaryDirectory`` is the owner of the tree — passing it back
    keeps cleanup one call at the case, which is where a leaking directory would be
    a failing case's second symptom.
    """
    tmp = TemporaryDirectory()
    root = Path(tmp.name) / "wb"
    (root / "config").mkdir(parents=True)
    for name in RUNTIME_DIRS:
        (root / name).mkdir()
    _json(root / "config" / "agent.json", AGENT)
    _json(root / "allowlist.json", ALLOWLIST)
    if populated:
        _populate(root)
    return root, tmp


def _populate(root: Path) -> None:
    """The smallest set of files that makes every section produce a row."""
    _json(root / "data" / "health.json", HEALTH)
    _json(root / "data" / "index.json", {
        "schema_version": 1,
        "issues": {"owner/demo#1": {"seen": 3, "cursor": "c1"}},
    })
    _json(root / "data" / "cursor.json", {"last": ""})
    _json(root / "data" / "ledger.json", LEDGER)
    for name in ("ledger.jsonl", "events.jsonl"):
        (root / "data" / name).write_text("", encoding="utf-8")
    _json(root / "archive" / "index.json", {"schema_version": 1, "batches": []})
    for layer, filename in LAYER_FILES.items():
        (root / "rules" / layer).mkdir(parents=True, exist_ok=True)
        (root / "rules" / layer / filename).write_text("# 规则\n", encoding="utf-8")
    _json(root / "config" / "model_profiles.json", {
        "schema_version": 2,
        "rotation": [{"model": "cb-deepseek-v4.1-flash", "effort": "high"}],
        "profiles": {"qa": {"model": "global-qa", "effort": "high"}},
    })
    _json(root / "atserve" / "questions" / f"{QUESTION['id']}.json", QUESTION)


def detail_pages(insp: dict) -> dict[str, str]:
    """The two **detail** pages, rendered — one per pattern route.

    ``registry.ENTRIES`` holds exact routes only, so the two pages that live under
    a pattern (``/projects/<项目短名>``, ``/questions/<问卷 id>``) are not rows and
    a matrix built from the table alone skips them. QA 7394862082 built the
    counter-example: an undefined token in ``render_project``'s title reached the
    rendered page while every case stayed green.

    The registry hands those two rows to the *list* renderers, so the detail
    renderers are named here. It lives in the fixture module rather than in the
    case file because it is a rendering helper, not an assertion — and the case
    file is at the 300-logic-line target.
    """
    return {
        "project-detail": projects_page.render_project(
            project_extra.page_view(insp, "demo"), "demo"),
        "question-detail": question_page.render_one(
            question_page.one_view(insp, QUESTION["id"])),
    }


def use(root: Path):
    """Point the product at ``root`` and restore the environment afterwards.

    A one-line delegation to :func:`page_support.bind_workbench_env`: the reset
    sequence (save, clear, ``_reset_cache``, restore, reset again) is the same in
    every scratch-workbench case, and this file is not the place to keep a fourth
    copy of it (#189 QA P1-2). Kept as a name because the walkthrough reads
    「点产品到 root」 rather than the mechanism.
    """
    return bind_workbench_env()


__all__ = ["AGENT", "ALLOWLIST", "HEALTH", "LAYER_FILES", "LEDGER", "QUESTION",
           "RUNTIME_DIRS", "build", "detail_pages", "use"]
