"""Which directory a session is created in, resolved from declared facts only.

Why this module exists (#166, user ruling 2026-11-30)
----------------------------------------------------
Three directories are in play and they are not derived from one another:

* the **workbench root** -- where ``config/`` and ``data/`` live;
* the **session root** -- where long-lived sessions (SR, scout, QA) are created,
  configured as ``agent.session_root``;
* a **project working directory** -- the checkout a worker edits, which
  ``allowlist.json`` names per project.

Measured failures: a PM created a QA session inside ``new_workbench/`` because
the directory's name sounded like the place to put it; an SR then decided the
parent must be the root. Both were guesses, and both were wrong. The rule that
replaces them is short -- *read the declaration, and refuse rather than infer* --
and it needs one place to live so the dispatcher and any scheduler ask the same
function.

Two entry points, no third:

* :func:`session_root` -- ``agent.session_root`` only. There is deliberately
  **no fallback**: not the parent of the workbench, not the workbench itself, not
  the current working directory. A deployment that has not declared it gets a
  refusal naming the key to set, because every runner-up answers a plausible
  directory that is the wrong one.
* :func:`resolve` -- the ``session`` keyword plus plain paths, so a caller can
  ask for "the declared session root" without knowing this module exists.
"""
from __future__ import annotations

from pathlib import Path

from . import agent_config

#: The declared key. Listed here once; the config page and the docs quote it.
SESSION_ROOT_KEY = "agent.session_root"


class SessionRootMissing(RuntimeError):
    """``agent.session_root`` is not configured. Never guessed, only refused.

    Deliberately not a ``config.ConfigError``: this is a *parameter* problem for
    the caller that asked for a session directory, and the dispatcher turns it
    into its own refusal with the key name spelled out. A shared exception would
    give one missing setting two exit codes.
    """


def session_root() -> str:
    """The declared session-creation directory, or raise.

    Returns the value verbatim (``~`` expanded): the caller creates a session in
    it, and a relative value would mean whatever directory that process happened
    to run from. An absolute declaration is the operator's decision and is not
    second-guessed here -- the refusal in :func:`resolve` checks existence.
    """
    raw = str(agent_config.get(SESSION_ROOT_KEY) or "").strip()
    if not raw:
        raise SessionRootMissing(
            f"未配置 {SESSION_ROOT_KEY}：长命会话（SR/scout/QA）的创建目录是部署事实，"
            f"不猜父目录、不猜工作台根。请在 {agent_config.config_path()} 里写 "
            f"\"agent\": {{\"session_root\": \"<绝对路径>\"}}，或用 --cwd <路径> 显式给")
    return str(Path(raw).expanduser())


def resolve(spec: str | None) -> str:
    """The directory ``spec`` names: the keyword, or the path as given.

    ``"session"`` (case-insensitive) means "the declared session root". Anything
    else is returned unchanged -- including ``""``, which the caller treats as
    "not given". Existence is checked by the caller that creates something, so a
    dry-run can print the answer without a directory having to exist yet.
    """
    text = str(spec or "").strip()
    if text.lower() == "session":
        return session_root()
    if text.lower() == "session:":
        raise SessionRootMissing("--cwd 'session:' 少了路径；写 --cwd session 取配置项")
    return text
