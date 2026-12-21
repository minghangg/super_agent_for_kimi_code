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

import os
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

    A relative value is anchored at the **workbench root** (#P1-1), never at the
    process working directory: ``"sessions"`` in a fresh root means
    ``<root>/sessions`` no matter which directory the dispatcher was started
    from.

    An absolute declaration is returned **verbatim** (after ``expanduser``).
    Absolute is decided by word form -- a leading separator, a drive, or a UNC
    prefix -- not by ``Path.is_absolute``: on Windows that answers False for
    ``/declared/runners`` (no drive letter), which would turn a declared
    absolute into a cwd-relative path and then re-root it on this machine's
    drive. The value an operator wrote is the value the caller gets.
    """
    raw = str(agent_config.get(SESSION_ROOT_KEY) or "").strip()
    if not raw:
        raise SessionRootMissing(
            f"未配置 {SESSION_ROOT_KEY}：长命会话（SR/scout/QA）的创建目录是部署事实，"
            f"不猜父目录、不猜工作台根。请在 {agent_config.config_path()} 里写 "
            f"\"agent\": {{\"session_root\": \"<绝对路径>\"}}，或用 --cwd <路径> 显式给")
    text = os.path.expanduser(raw)
    if _is_absolute_form(text):
        return text
    return str((_workbench_base() / text).resolve())


def _is_absolute_form(text: str) -> bool:
    """Is ``text`` absolute by **word form**, on either platform's rules?

    ``os.path.isabs`` alone is not enough, in either direction:

    * on Windows it says False for a leading ``/`` (a POSIX-style absolute with
      no drive), and that is the value a deployment migrating from another
      machine carries;
    * on Linux it says False for ``C:/declared/runners``, and refusing that
      would anchor a migrated Windows path **under** the workbench root —
      ``<root>/C:/declared/runners`` — which is neither machine's directory.

    So the form is decided here, once, for both platforms: a drive letter or a
    UNC prefix is absolute everywhere, and so is a leading separator by the
    convention the value was written in.

    A drive is matched on **word form**, not on there being a ``:`` anywhere: a
    relative name like ``a:b`` must stay relative, so the test is "single ASCII
    letter, colon, separator or end".
    """
    if os.path.isabs(text):
        return True
    if text.startswith(("/", "\\")):
        return True
    if len(text) >= 2 and text[1] == ":":
        head = text[0]
        if head.isascii() and head.isalpha():
            return len(text) == 2 or text[2] in ("/", "\\")
    return False


def _workbench_base() -> Path:
    """The directory a relative ``agent.session_root`` is anchored at.

    The resolved workbench root; when none resolves, the private file's own
    directory's parent (``<root>/config/agent.json`` -> ``<root>``), so a value
    written into a root still anchors there rather than at the caller's cwd.
    """
    root, _source = agent_config.root()
    if root is not None:
        return Path(root)
    return Path(agent_config.config_path()).parent.parent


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
