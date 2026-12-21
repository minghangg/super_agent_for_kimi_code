"""Where the private workbench is: one root, resolved once, never guessed.

Why this module exists (#81 里程碑 1)
------------------------------------
``agent_config`` was already at 489 physical lines with a 5 % reduction owed on
its next touch, and the root rule is not a loader concern: it answers "which
directory is this deployment", not "which layer supplied a value". The rule
lives here, takes its inputs explicitly, imports nothing from ``agent_config``
(so there is no cycle), and ``agent_config`` delegates to it.

The three layers, in order -- argument, then ``$SAFKC_WORKBENCH``, then the
**evidence-only** reverse inference:

* an explicit argument (``--root``) wins: the operator typed it this run;
* the environment variable is the deployment's answer;
* the reverse inference exists so a workbench that predates the variable can
  still be found, and it is deliberately narrow. ``brief._lwa_root`` used to
  read the session stream's parent and require it to be *named* ``state``; that
  answered a plausible path for ever once a root moved to ``data`` (#140). Here
  the inference needs **two pieces of evidence** -- a real ``events.jsonl``
  under the runtime root, and workbench markers in the candidate -- and the
  caller must still say WARN. No evidence, no answer: :class:`WorkbenchRootMissing`.

A fourth layer sits between the variable and the inference: the retired key name
a deployment still writes. It is the same fact under an older name, so it is a
*declared* layer rather than a derived one, and its ordering with the variable —
plus the sentences a migration owes — live in
:mod:`super_agent.workbench_root_declared` (#147).

Nothing in this module returns a default directory. A wrong root is not a
degraded run: every path below it follows, and the engine would write a
deployment's state into this checkout.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from . import workbench_root_declared as declared_mod
from .config import ConfigError

#: This package's parent directory. Recomputed here rather than imported from
#: ``agent_config`` (which imports *this* module): a cycle for one path is the
#: kind of coupling that later turns into an import-order bug.
CHECKOUT = Path(__file__).resolve().parents[1]

#: ``$SAFKC_WORKBENCH``: the private workbench directory. Defined in the declared
#: module (where the ordering lives) and re-exported so every existing caller
#: keeps reading it from here.
WORKBENCH_ENV = declared_mod.WORKBENCH_ENV

#: ``""``-when-empty, ``~``-expanded: re-exported from the declared module, which
#: owns the two spellings of "not configured".
normalize = declared_mod.normalize

#: The private-file schema this checkout knows how to read.
SCHEMA_VERSION = 1

#: Files/directories that mean "this directory is a workbench". Used only by the
#: reverse inference: a candidate without one of these is not evidence.
WORKBENCH_MARKERS = ("config/agent.json", "engine.json", "allowlist.json", "data")

#: The private document **inside a workbench root**. Not
#: ``agent_config.CONFIG_REL``: that one is relative to this checkout, where the
#: default root is ``new_workbench/``, so its first element names the root. From
#: inside a root the remaining path is this.
CONFIG_REL = ("config", "agent.json")

#: The directory name the pre-#81 layout used under the checkout. A relative
#: value that starts with it and exists there was written against the checkout.
CHECKOUT_LAYOUT_PREFIX = "new_workbench"

#: How much of the digest a human reads. Long enough to tell two files apart,
#: short enough to paste into a comment.
REVISION_CHARS = 12


class WorkbenchRootMissing(ConfigError):
    """No workbench root could be resolved; the message names all three ways.

    A ``ConfigError`` (hence ``ValueError``) so the CLI entry's one handler turns
    it into rc=2 with the message intact, exactly like :class:`AgentConfigError`,
    and a refusal because a fallback would be a wrong answer: the cwd is not a
    workbench, and this checkout is not the deployment.
    """


def has_markers(candidate: Path) -> bool:
    """True when ``candidate`` holds at least one workbench marker."""
    return any((candidate / marker).exists() for marker in WORKBENCH_MARKERS)


def infer_from_runtime(session_root, *, checkout=None) -> Path | None:
    """The workbench above a runtime root, or ``None`` when the evidence is thin.

    Evidence required: ``<session_root>/events.jsonl`` is a real file **and**
    the candidate carries a workbench marker. Both are checked against the
    filesystem, so a directory that merely has a familiar name is not enough.

    ``checkout`` is this package's own directory and is **never** accepted as the
    answer. Its ``data/`` holds an ``events.jsonl`` whenever the engine ran from
    here, and its ``config/allowlist.json`` is a marker, so without this guard
    the inference answers "the safkc checkout is a workbench" — measured: a bare
    ``inspect`` in the checkout reported ``source=inferred`` pointing at the
    repository itself, and every path below it would then resolve into a source
    tree that is not a deployment.

    The candidate is tried as itself first (a workbench whose runtime root is
    the workbench), then as its parent (``<wb>/data``). Order matters: taking
    the parent first would climb out of a workbench that keeps runtime files at
    its top level.
    """
    if not session_root:
        return None
    root = Path(session_root)
    if not (root / "events.jsonl").is_file():
        return None
    refused = Path(checkout).resolve() if checkout is not None else None
    for candidate in (root, root.parent):
        if not has_markers(candidate):
            continue
        resolved = candidate.resolve()
        if refused is not None and resolved == refused:
            continue
        return resolved
    return None


#: The declared layers live in :mod:`super_agent.workbench_root_declared` (#147):
#: one ordering, one set of sentences. Re-exported so a caller that already
#: imports this module keeps one import and does not grow a second chain.
declared_root = declared_mod.declared_root
declared_text = declared_mod.declared_text
declared_warning = declared_mod.declared_warning
declared_or_warn = declared_mod.declared_or_warn
legacy_warning = declared_mod.legacy_warning
named_warning = declared_mod.named_warning
WORKBENCH_KEY = declared_mod.WORKBENCH_KEY
declared_keys = declared_mod.declared_keys
declared_keys_of = declared_mod.declared_keys_of
resolve_of = declared_mod.resolve_of
text_of = declared_mod.text_of


def resolve_root(override=None, *, env=None, inferred=None, named=None,
                 legacy=None, checkout=None) -> tuple[Path, str]:
    """``(root, source)`` -- ``argument``, ``env``, ``named``, ``legacy`` or
    ``inferred``.

    ``inferred`` is a *candidate* the caller already has evidence for (it runs
    :func:`infer_from_runtime` itself, because only it knows where the runtime
    root is). Passing ``None`` means "no evidence", not "look harder".

    ``named`` and ``legacy`` are the two written keys' texts, passed by the
    caller that may read them (see :func:`super_agent.workbench_root_declared`).
    The environment sits **before** both on purpose, and the neutral name before
    the retired one: the variable is the answer a deployment gives today, the
    neutral key is what the documentation now says to write, and the retired key
    is only what it used to be called (#147 判据 1).

    ``checkout`` is unused by the decision and kept out of the signature on
    purpose: a checkout is not a workbench, and accepting it would invite the
    fallback this module exists to refuse.
    """
    explicit = normalize(override)
    if not explicit:
        from . import agent_config_roots
        explicit = normalize(str(agent_config_roots.root_override() or ""))
    if explicit:
        return Path(explicit).resolve(), "argument"
    declared, source = declared_root(env=env, named=named, legacy=legacy)
    if declared is not None:
        return declared, source
    if inferred is not None and has_markers(Path(inferred)):
        return Path(inferred).resolve(), "inferred"
    raise WorkbenchRootMissing(
        "工作台根未解析：$SAFKC_WORKBENCH 未设，且没有可反推的 events.jsonl 证据。"
        "三选一：①设 $SAFKC_WORKBENCH=<你的工作台目录>；②传 --root <目录>；"
        "③先跑 init 建工作台。这里不会回落到当前目录或本仓。")


def inferred_warning(resolved) -> str:
    """The one sentence an inferred root owes the reader (#155 S4).

    Two entry points print it — ``inspect`` and the ``once``/``run`` startup
    check — and they used to have separate copies of the idea, so ``once`` had
    none at all. One definition here keeps them from drifting again.
    """
    return (f"工作台根是反推得到的（{resolved}）；建议显式设 "
            f"${WORKBENCH_ENV}")


def revision(path) -> str:
    """First :data:`REVISION_CHARS` hex of the file's SHA-256; ``""`` if absent.

    The revision is a property of the **bytes on disk**, so two readers agree
    without a lock and a save that changed nothing keeps the revision. It is
    not a counter: a counter needs a writer to keep it honest, and the point of
    reporting one here is to detect "someone else changed the file".
    """
    target = Path(path)
    try:
        raw = target.read_bytes()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise OSError(f"读不出 {target}：{type(exc).__name__}: {exc}") from None
    return hashlib.sha256(raw).hexdigest()[:REVISION_CHARS]


def config_root(config_path) -> Path | None:
    """The workbench root a private file belongs to, or ``None`` when unclear.

    The one structural rule: a workbench keeps its private file at
    ``<root>/config/agent.json`` (:data:`CONFIG_REL`). So the grandparent of a
    path ending in that shape **is** the root — the same answer for the checkout's
    default ``new_workbench/config/agent.json`` and for a root ``init`` built.

    Checked by shape, not by directory name near the cwd: a file at
    ``<tmp>/agent.json`` has no root to point at, and answering "its parent" for
    it would anchor a deployment's state dir at an arbitrary temp directory.
    """
    if not config_path:
        return None
    path = Path(config_path)
    if tuple(path.parts[-len(CONFIG_REL):]) != CONFIG_REL:
        return None
    return path.parents[len(CONFIG_REL) - 1]


def schema_problem(doc) -> str:
    """Why ``doc`` cannot be declared :data:`SCHEMA_VERSION`; ``""`` means fine.

    A missing key is fine: the version was introduced after deployments already
    had a file, and refusing them would break every upgrade. A *different*
    integer is not: that file was written for other rules, and reading it under
    these is the "looks configured, is not" failure this repository keeps paying
    for.
    """
    if not isinstance(doc, dict):
        return f"顶层应是 JSON 对象，实际是 {type(doc).__name__}"
    declared = doc.get("schema_version")
    if declared is None:
        return ""
    if isinstance(declared, bool) or not isinstance(declared, int):
        return f"schema_version 应是整数，实际是 {declared!r}"
    if declared != SCHEMA_VERSION:
        return (f"schema_version={declared} 高于/低于本机支持的 {SCHEMA_VERSION}："
                "这份配置是另一套规则写的，不能按当前规则解释")
    return ""


def is_checkout_layout_value(raw, *, checkout=None) -> bool:
    """True when ``raw`` names **this checkout's** pre-#81 layout, and it exists.

    The word ``new_workbench`` is where the old layout lived: ``<checkout>/
    new_workbench/{config,data,state}``. A deployment that predates
    ``$SAFKC_WORKBENCH`` wrote relative values with that prefix, and they mean
    "relative to the checkout" — not "relative to whichever workbench happens to
    declare them now".

    The existence check is part of the rule, not a convenience: a value starting
    with that word but pointing at nothing under the checkout carries no such
    meaning, and re-anchoring it at the workbench is the honest answer.
    """
    text = normalize(raw)
    if not text:
        return False
    first = text.replace("\\", "/").split("/", 1)[0]
    if first != CHECKOUT_LAYOUT_PREFIX:
        return False
    base = Path(checkout).resolve() if checkout is not None else CHECKOUT
    return (base / text).exists()


def anchor_for_value(raw, *, config_path=None, root=None, checkout=None) -> Path:
    """The anchor **for this value**: checkout for a legacy layout value, else the root.

    Two facts have to hold at once, and they pull in opposite directions
    (QA 7246069904):

    * a relative value inside a new workbench resolves under that workbench;
    * a relative value that names the checkout's own layout keeps resolving
      against the checkout, because rewriting it is a migration, not a
      resolution rule.

    Choosing by the file's shape alone satisfied the first and broke the second:
    the production file sits at ``<lwa>/new_workbench/config/agent.json``, so the
    derived root became ``<lwa>/new_workbench``, and a value written as
    ``new_workbench/config/project_env`` resolved to
    ``<lwa>/new_workbench/new_workbench/config/project_env`` — a directory that
    does not exist, which ``dispatch_cli`` then dropped **silently**.

    The decision therefore belongs to the value, with the file's shape as the
    fallback for values that say nothing about the checkout.
    """
    if is_checkout_layout_value(raw, checkout=checkout):
        return Path(checkout).resolve() if checkout is not None else CHECKOUT
    return anchor(config_path, root=root)


def anchor(config_path=None, *, root=None) -> Path:
    """The directory a **relative** declared path resolves against.

    Ordered: an explicit workbench root, then the root the private file belongs
    to, then — when the file says nothing about a root — this package's checkout,
    which is the pre-#81 answer every existing deployment relies on.

    This is the join that was missing (QA 7245728744 P0-1): the root rule lived
    in one module and the anchoring in another, so ``init`` wrote ``"data"`` into
    a fresh workbench and the loader resolved it against *this* checkout. A
    generated workbench wrote its runtime into the safkc repository, which is the
    "two sources of truth" failure #81 exists to remove, one layer down.
    """
    if root is not None:
        return Path(root)
    derived = config_root(config_path)
    if derived is not None:
        return derived
    return CHECKOUT


__all__ = [
    "CONFIG_REL", "REVISION_CHARS", "SCHEMA_VERSION", "WORKBENCH_ENV",
    "WorkbenchRootMissing", "anchor", "config_root", "has_markers",
    "infer_from_runtime", "inferred_warning", "normalize", "resolve_root",
    "revision", "schema_problem",
]
