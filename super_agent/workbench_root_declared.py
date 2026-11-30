"""The declared workbench root: `$SAFKC_WORKBENCH` first, then the two key names.

Why this module exists
----------------------
The ordering is one rule, and it used to be spelled in three places — the loader,
``brief`` and ``autostart`` — each reading the old key directly and each free to
drift. It is now one module with one answer, plus the sentences a deployment
owes when it runs on a name that is being retired.

Three layers, in order, all *declared*:

1. ``$SAFKC_WORKBENCH`` — the answer a deployment gives today;
2. ``engine.workbench_root`` — the neutral spelling of the same fact;
3. the retired key name — still works, still says WARN.

Layer 2 exists because a key the documentation tells people to write must have
a reader (QA 7276291136 P1-2: introducing the name without reading it is the
same "two sources of truth" this ticket exists to remove, only moved inside the
package).

**Relative values are not resolved here.** ``Path.resolve()`` would anchor them
at the process's working directory, so one configuration file would answer two
ways depending on where the command was typed (QA 7276291136 P1-3: before this,
the loader returned ``"new_workbench"`` verbatim and the downstream
:func:`super_agent.workbench_root.anchor_for_value` anchored it at the checkout).
Only absolute values are normalized; a relative one is handed on as written, and
the caller that needs a directory resolves it under the rule that owns that
question.

Two facts stay apart on purpose:

* **The key names are private values.** Only :mod:`super_agent.agent_config` may
  spell them, so every function here takes what it needs as parameters.
* **This module reads no file.** It takes the declared texts as arguments, which
  keeps "only the loader reads a private value" true and lets a test drive the
  ordering with three strings.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

#: ``$SAFKC_WORKBENCH`` exists so a new deployment never learns a historical name.
WORKBENCH_ENV = "SAFKC_WORKBENCH"

#: The neutral key name — what the documentation tells a deployment to write.
#: The retired name is a *parameter* here (``keys[1]``), because spelling it is
#: the loader's job: :mod:`super_agent.agent_config` is the only module allowed to
#: name a private key. Both names travel together because every caller needs the
#: pair to say which one answered (QA 7276291136 P1-2).
WORKBENCH_KEY = "engine.workbench_root"

#: The two key names as ``source`` words. ``named`` is the neutral spelling, so a
#: caller can print which layer answered without reaching for the key itself.
SOURCE_ENV = "env"
SOURCE_NAMED = "named"
SOURCE_LEGACY = "legacy"


def normalize(raw) -> str:
    """``""`` when nothing was given, else the ``~``-expanded text."""
    text = str(raw or "").strip()
    return os.path.expanduser(text) if text else ""


def as_path(text: str) -> Path:
    """An absolute ``text`` normalized; a relative one **kept relative**.

    The wrapper exists so the rule has one spelling: a relative value's anchor is
    a decision (checkout, or the declaring workbench), and taking it here would
    make the process's current directory that decision.
    """
    path = Path(text)
    return path.resolve() if path.is_absolute() else path


def declared_root(*, env=None, named=None, legacy=None) -> tuple[Path | None, str]:
    """``(root, source)`` from the three declared layers; ``(None, "")`` if none.

    ``source`` is ``"env"``, ``"named"``, ``"legacy"`` or ``""`` — the word a
    caller prints so an operator can see which layer answered without reading the
    configuration file.
    """
    environ = os.environ if env is None else env
    for text, source in ((normalize(environ.get(WORKBENCH_ENV)), SOURCE_ENV),
                         (normalize(named), SOURCE_NAMED),
                         (normalize(legacy), SOURCE_LEGACY)):
        if text:
            return as_path(text), source
    return None, ""


def declared_text(*, env=None, named=None, legacy=None) -> str:
    """The declared root as text; ``""`` when no layer names one."""
    root, _source = declared_root(env=env, named=named, legacy=legacy)
    return "" if root is None else str(root)


def named_warning(key: str, value) -> str:
    """The WARN for "the variable answered and a written key says something else".

    Silence here would look like agreement: a reader who edits the file and sees
    no change has to be told which of the two won.
    """
    return (f"${WORKBENCH_ENV} 已生效，{key}={value} 被忽略；"
            f"建议删掉该键并迁移到 ${WORKBENCH_ENV}")


def legacy_warning(key: str, value) -> str:
    """The WARN the retired key name owes the reader (判据 1/2)."""
    return (f"{key} 是旧键名（语义是工作台根）；请改用 ${WORKBENCH_ENV}，"
            f"当前值 {value}")


def declared_warning(named, legacy, *, keys: tuple[str, str], env=None) -> str:
    """The one WARN the declared layers owe, or ``""`` when they owe none.

    Four answers, and the two silent ones matter as much as the loud ones:

    * the retired name answered -> it works, and the reader must know the value
      came from a name being retired;
    * the variable answered and a written key disagrees -> loud, naming that key;
    * the neutral name answered, or both name one directory -> silent: this is a
      migrated deployment, and warning about it trains readers to ignore the line;
    * nothing answered -> silent; the refusal belongs to the caller.
    """
    root, source = declared_root(env=env, named=named, legacy=legacy)
    written = normalize(named)
    retired = normalize(legacy)
    if source == SOURCE_LEGACY:
        return legacy_warning(keys[1], root)
    if source == SOURCE_ENV:
        for text, name in ((written, keys[0]), (retired, keys[1])):
            if text and as_path(text) != root:
                return named_warning(name, text)
    return ""


#: Notes already printed in this process, so one command says a migration once.
#: Measured: ``doctor`` asks the loader for the root twice (the workbench line and
#: the engine's own report), and the reader saw the same sentence twice inside one
#: screen — which is how a warning teaches people to skip warnings.
_SAID: set[str] = set()


def say_once(note: str, *, stream=None) -> None:
    """Print ``note`` on stderr unless this process already printed that exact one.

    Deliberately **not** per-call-site: the duplication comes from two callers
    asking one question, so the deduplication has to live where the sentence is
    made. A test that wants a fresh count calls :func:`_reset_said`.
    """
    if not note or note in _SAID:
        return
    _SAID.add(note)
    print(f"[WARN] {note}", file=stream or sys.stderr)


def _reset_said() -> None:
    """Forget what was said (tests, and a caller that wants a second report)."""
    _SAID.clear()


def declared_keys_of(reader, retired_key: str):
    """A zero-argument reader for the pair, for a caller that passes it on."""
    return lambda: declared_keys(reader, retired_key)


def declared_keys(reader, retired_key: str) -> tuple[str, str]:
    """``(neutral, retired)`` as the loader's own reader answers them.

    ``reader`` is ``agent_config.get`` and ``retired_key`` is the name it spells:
    this module reads no file, so the private read stays in the only module
    allowed to do it, while the *pair* — which both callers need — lives here
    (#147 QA round 2 P1: ``workbench_service`` reached into a private function
    for exactly this pair).
    """
    return normalize(reader(WORKBENCH_KEY)), normalize(reader(retired_key))


def declared_or_warn(reader, *, keys: tuple[str, str], env=None) -> tuple[Path | None, str]:
    """``declared_root`` plus the WARN, printed where the caller's output is not.

    ``reader`` returns ``(neutral text, retired text)``, so the one module allowed
    to name a private key keeps its own reader and this one keeps the rule. The
    note goes to stderr: a brief or a verification report is consumed by a script,
    and a migration note must not join its numbers.
    """
    named, legacy = reader()
    say_once(declared_warning(named, legacy, keys=keys, env=env))
    return declared_root(env=env, named=named, legacy=legacy)


def text_of(reader, retired_key: str, *, env=None) -> str:
    """The declared root as text, WARN included; ``""`` when nothing is declared."""
    named, legacy = declared_keys(reader, retired_key)
    say_once(declared_warning(named, legacy, keys=(WORKBENCH_KEY, retired_key),
                              env=env))
    return declared_text(env=env, named=named, legacy=legacy)


def resolve_of(reader, retired_key: str, *, env=None, inferred=None) -> tuple[Path, str]:
    """``resolve_root`` with the layered key supplied by ``reader``.

    The dance — read both keys, say the sentence they owe, hand them to the chain
    — is the same in every caller, and a second copy is how one of them ends up
    silent or, worse, answers from a shorter chain (QA 7276291136 P0: ``doctor``
    called ``resolve_root(None)`` and reported "not configured" for a deployment
    the engine was using).

    :class:`WorkbenchRootMissing` propagates unchanged.
    """
    named, legacy = declared_keys(reader, retired_key)
    say_once(declared_warning(named, legacy, keys=(WORKBENCH_KEY, retired_key),
                              env=env))
    from . import workbench_root

    return workbench_root.resolve_root(named=named, legacy=legacy, env=env,
                                       inferred=inferred)


__all__ = ["SOURCE_ENV", "SOURCE_LEGACY", "SOURCE_NAMED", "WORKBENCH_ENV",
           "WORKBENCH_KEY",
           "as_path", "declared_keys", "declared_or_warn",
           "declared_root", "declared_text",
           "declared_warning", "legacy_warning", "named_warning", "normalize",
           "resolve_of", "say_once", "text_of"]
