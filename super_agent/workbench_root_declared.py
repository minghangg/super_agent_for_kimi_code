"""The declared workbench root: `$SAFKC_WORKBENCH` first, the old key second (#147).

Why this module exists
----------------------
The ordering is one rule, and it used to be spelled in three places — the loader,
``brief`` and ``autostart`` — each reading the old key directly and each
free to drift. It is now one module with one answer, plus the sentences a
deployment owes when it is running on the retired name.

Two facts stay apart on purpose:

* **The key name is a private value.** Only :mod:`super_agent.agent_config` may
  spell it, so every function here takes the key as a parameter and this module
  never names one.
* **This module reads no file.** It takes the legacy text as an argument, which
  keeps "only the loader reads a private value" true and lets a test drive the
  ordering with two strings.

The ordering is a policy, not a guess: the environment variable is the answer a
deployment gives today, and the old key is what it used to be called. Neither is
dropped — removing the key is a later ticket that first confirms every deployment
has migrated.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

#: ``$SAFKC_WORKBENCH`` exists so a new deployment never learns a historical name.
#: Defined once, in :mod:`super_agent.workbench_root`, and re-exported by callers
#: that already import this module.
WORKBENCH_ENV = "SAFKC_WORKBENCH"


def normalize(raw) -> str:
    """``""`` when nothing was given, else the ``~``-expanded text."""
    text = str(raw or "").strip()
    return os.path.expanduser(text) if text else ""


def declared_root(*, env=None, legacy=None) -> tuple[Path | None, str]:
    """``(root, source)`` from the two declared layers; ``(None, "")`` if neither.

    ``source`` is ``"env"``, ``"legacy"`` or ``""`` — the word a caller prints so
    an operator can see which layer answered without reading the config.
    """
    environ = os.environ if env is None else env
    from_env = normalize(environ.get(WORKBENCH_ENV))
    if from_env:
        return Path(from_env).resolve(), "env"
    from_legacy = normalize(legacy)
    if from_legacy:
        return Path(from_legacy).resolve(), "legacy"
    return None, ""


def declared_text(legacy, *, env=None) -> str:
    """The declared root as text; ``""`` when neither layer names one."""
    root, _source = declared_root(env=env, legacy=legacy)
    return "" if root is None else str(root)


def legacy_warning(key: str, value) -> str:
    """The WARN a retired key name owes the reader (判据 1/2)."""
    return (f"{key} 是旧键名（语义是工作台根）；请改用 ${WORKBENCH_ENV}，"
            f"当前值 {value}")


def shadowed_warning(key: str, value) -> str:
    """The WARN for "the variable answered and the old key says something else".

    Silence here would look like agreement: a reader who edits the old key and
    sees no change has to be told which of the two won.
    """
    return (f"${WORKBENCH_ENV} 已生效，{key}={value} 被忽略；"
            f"建议删掉旧键并迁移到 ${WORKBENCH_ENV}")


def declared_warning(legacy, *, key: str, env=None) -> str:
    """The one WARN the declared layers owe, or ``""`` when they owe none.

    Three answers, and the two silent ones matter as much as the loud one:
    a disagreement is loud, the retired name answering is loud, and agreement or
    silence says nothing — warning about a migrated deployment trains readers to
    ignore the line.
    """
    root, source = declared_root(env=env, legacy=legacy)
    other = normalize(legacy)
    if source == "env":
        if not other or Path(other).resolve() == root:
            return ""
        return shadowed_warning(key, other)
    if source == "legacy":
        return legacy_warning(key, root)
    return ""


def declared_or_warn(reader, *, key: str, env=None, stream=None) -> tuple[Path | None, str]:
    """``declared_root`` plus the WARN, printed where the caller's output is not.

    ``reader`` is a zero-argument callable returning the legacy text, so the one
    module allowed to name a private key keeps its own reader and this one keeps
    the rule. ``stream`` defaults to stderr: a brief or a verification report is
    consumed by a script, and a migration note must not join its numbers.
    """
    legacy = reader()
    note = declared_warning(legacy, key=key, env=env)
    if note:
        print(f"[WARN] {note}", file=stream or sys.stderr)
    return declared_root(env=env, legacy=legacy)


def text_of(reader, *, key: str, env=None) -> str:
    """The declared root as text, WARN included; ``""`` when neither layer names one."""
    resolved, _source = declared_or_warn(reader, key=key, env=env)
    return "" if resolved is None else str(resolved)


def resolve_of(reader, *, key: str, env=None, inferred=None) -> tuple[Path, str]:
    """``resolve_root`` with the legacy layer supplied by ``reader``.

    The three-line dance — read the retired key, say the sentence it owes, hand
    it to the chain — is the same in every caller, and a second copy is how one
    of them ends up silent. :class:`WorkbenchRootMissing` propagates unchanged.
    """
    legacy = reader()
    note = declared_warning(legacy, key=key, env=env)
    if note:
        print(f"[WARN] {note}", file=sys.stderr)
    from . import workbench_root

    return workbench_root.resolve_root(legacy=legacy, env=env, inferred=inferred)


__all__ = ["WORKBENCH_ENV", "declared_or_warn", "declared_root", "declared_text",
           "declared_warning", "legacy_warning", "normalize", "resolve_of",
           "shadowed_warning", "text_of"]
