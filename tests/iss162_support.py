"""Helpers for the #162 tests: an isolated profile table and a dispatch argv.

Isolation matters here more than usual: ``pick_worker_model`` reads its path from
``agent_config``, so a test that forgot to redirect it would read (or create) the
real deployment's table. :func:`isolated_table` redirects both the module hook and
the cached config, writes the table, and restores everything -- including the
``agent_config`` cache -- on exit.

Run: ``python -m pytest tests/test_iss162_project_models.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
from pathlib import Path

from super_agent import agent_config
from super_agent import pick_worker_model as picker


@contextlib.contextmanager
def isolated_table(table: dict):
    """Write ``table`` to a temp file and point the picker at it for one block."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "model_profiles.json"
        path.write_text(json.dumps(table, ensure_ascii=False), encoding="utf-8")
        saved = os.environ.get(agent_config.ENV_FILE)
        os.environ[agent_config.ENV_FILE] = str(Path(tmp) / "no-agent.json")
        agent_config._reset_cache()
        original = picker._profiles_path
        picker._profiles_path = lambda: str(path)
        try:
            yield path
        finally:
            picker._profiles_path = original
            if saved is None:
                os.environ.pop(agent_config.ENV_FILE, None)
            else:
                os.environ[agent_config.ENV_FILE] = saved
            agent_config._reset_cache()


def cmd(*flags: str) -> tuple[int, str, str]:
    """Run ``pick_worker_model.main`` in-process and capture its output.

    The table comes from :func:`isolated_table`, which redirects the module hook,
    so no path is passed here -- a caller cannot accidentally point at the real
    deployment's table.
    """
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = picker.main(list(flags))
    return rc, out.getvalue().strip(), err.getvalue().strip()


def dispatch_cwd(key: str, extra: list[str]) -> list[str]:
    """A ``--detach`` dispatch argv whose session directory names ``key``.

    ``--cwd`` is what the dispatcher reads the project key from when
    ``--project`` is omitted, so the directory really has to be created.
    """
    cwd = Path(tempfile.mkdtemp()) / key
    cwd.mkdir()
    return ["--task", "do work", "--cwd", str(cwd), "--detach",
            "--no-activate", "--skip-quota-gate", *extra]
