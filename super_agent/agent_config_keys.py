"""The private-layer tables: which env var holds which key, and the neutral floor.

Why this module exists (#81 里程碑 1)
------------------------------------
These are two data literals with no behaviour: a per-key environment map and the
neutral built-in values. They sat in ``agent_config`` between the loader's
imports and its functions, which is most of why that module could not take the
workbench-root work without going over its line budget.

Nothing here reads a file or consults an environment variable; ``agent_config``
re-exports both names, so ``agent_config.ENV`` and ``agent_config.DEFAULTS`` keep
answering for every existing caller and every existing test.

``CHECKOUT`` is recomputed here rather than imported from ``agent_config``: this
module is imported **by** it, and a cycle between two modules that both only need
a path is the kind of coupling that later turns into an import-order bug. The
value is the package's parent directory either way.
"""
from __future__ import annotations

from pathlib import Path

CHECKOUT = Path(__file__).resolve().parents[1]

# Per-key environment overrides. A key listed here is read from the variable
# first and from the JSON file second; a key not listed here is file-only.
# ``github.token_env`` is absent on purpose: see tests/test_token_env_collision.py (#135).
ENV = {
    "paths.state_dir": "SESS_EVENTS_STATE_DIR",
    "paths.engine_state_dir": "SAFKC_ENGINE_STATE_DIR",
    "paths.project_env_dir": "SAFKC_PROJECT_ENV_DIR",
    "paths.sessions_dir": "SESS_WIRE_ROOT",
    "github.projects_file": "SAFKC_PROJECTS_FILE",
    "github.allowlist_file": "SAFKC_ALLOWLIST",
    "quota.config_file": "DEV_QUOTA_CONFIG",
    "quota.cores_dir": "DEV_QUOTA_CORES_DIR",
    "models.profiles_file": "SAFKC_MODEL_PROFILES",
    "charter.root": "SAFKC_CHARTER_ROOT",
    # ISS-95: the two halves of a charter. The baseline is the general text that
    # ships with the package; the supplement is this deployment's private
    # addition. Both are overridable so a test can point them at a temp dir.
    "charter.baseline_root": "SAFKC_CHARTER_BASELINE",
    "charter.supplement_root": "SAFKC_CHARTER_SUPPLEMENT",
    # #191: the two layers below the baseline. ``repo_root`` is the workbench
    # layer under its new name (it defaults to ``supplement_root``, so a
    # deployment that declared only the old key reads exactly what it read
    # before). ``project_root`` is one project's own additions; unset means
    # ``<project cwd>/.kimi/rules``.
    "charter.repo_root": "SAFKC_CHARTER_REPO",
    "charter.project_root": "SAFKC_CHARTER_PROJECT",
    # ISS-95: the session contract ships with the package. A deployment may point
    # this at its own copy; unset means "use the shipped one", never "use the
    # workbench's" -- that dependency is what made the package unusable elsewhere.
    "charter.contract_file": "SAFKC_CHARTER_CONTRACT",
    "roles.prefixes": "SAFKC_SUPERVISOR_ALIASES",
    "dispatch.console": "SAFKC_DISPATCH_CONSOLE",
    # #166: a deployment may point this at its own runner directory without
    # editing the private JSON (CI, a second checkout). Path rule, not a new key.
    "agent.session_root": "SAFKC_SESSION_ROOT",
    # ISS-100 D1: the command ``close`` uses to archive the sessions it bound.
    # Deliberately absent from ``DEFAULTS`` below: the public default lives in
    # :mod:`super_agent.config`, and a second copy there would be injected by the
    # override merge on every run, outranking a ``--config`` file's own value.
    "engine.session_archive_cmd": "SAFKC_ARCHIVE_CMD",
    "engine.supervisor_sid": "SAFKC_SUPERVISOR_SID",
}

# Neutral built-ins. None of these names a real project, account, host path or
# private role spelling: those belong in the untracked file.
DEFAULTS = {
    "github.projects": {},
    "github.projects_file": "",
    "github.token_env": "GITHUB_TOKEN",
    "github.token_file": str(CHECKOUT / "auth" / "github.env"),
    # No default for ``github.allowlist_file``: a placeholder path here would
    # outrank a deployment's own ``--config``. See ``agent_config``'s docstring.
    "github.allowlist_file": "",
    "paths.state_dir": "",
    "paths.project_env_dir": "",
    "paths.sessions_dir": "",
    # #140 QA 7222834246: the pre-migration runtime root. Without a declaration
    # here the value a deployment writes is never read, so every reader saw
    # "no legacy root" no matter what the file said.
    "legacy_state_dir": "",
    # #166 (user ruling 2026-11-30): where long-lived sessions are created. A
    # separate fact from the workbench root and from a project's cwd -- the three
    # are not derived from one another, and deriving one was how a QA session
    # once landed inside the workbench. Empty means "not configured": the caller
    # refuses and names this key, because every guessed runner-up is a wrong
    # directory rather than a degraded one.
    "agent.session_root": "",
    "quota.config_file": "",
    "quota.cores_dir": "",
    "models.profiles_file": "",
    "charter.root": "",
    "charter.baseline_root": "",
    "charter.supplement_root": "",
    "charter.repo_root": "",
    "charter.project_root": "",
    "charter.project_prefixes": {},
    "charter.map": {},
    "roles.prefixes": {},
    "dispatch.console": "-m super_agent.dispatch_cli",
    # ISS-101: scheduled-task names per autostart part. Empty in the public
    # floor -- a task name is a deployment fact, and guessing one would register
    # or verify the wrong task instead of refusing.
    "autostart.tasks": {},
}

__all__ = ["CHECKOUT", "DEFAULTS", "ENV"]
