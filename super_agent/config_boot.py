"""Boot-time honesty checks for the run path (#155).

``doctor`` already answers "is this deployment configured" — and the answer is
right. The problem this module fixes is that **only** ``doctor`` answers it:
``once`` and ``run`` used to take a rejected or empty allowlist and a guessed
workbench root and run a round that could not do anything, printing ``rc=0``
and no line at all. A newcomer who runs ``once`` then cannot tell "three ways
of being misconfigured" from "there was nothing to do today".

So the same judgement is made once, at startup, and reported through the exit
code and the existing stdout convention. Three rules:

* an allowlist that does **not** load at all is fatal (rc=2, see ``cli``):
  nothing is allowed, so a round would be a no-op dressed up as success;
* an allowlist that loads but allows **zero** projects is a WARN, never a
  failure: README says an empty table is legal and means "allow nothing", and
  turning that into rc≠0 would contradict it;
* a workbench root that was **inferred** is a WARN, with the same sentence
  ``inspect`` prints — one definition, in :func:`workbench_root.inferred_warning`.

Nothing here prints. :mod:`super_agent.cli` renders, exactly like
``cli_workbench`` does for ``inspect``, so a test can assert on the data and
the two entry points cannot drift.
"""
from __future__ import annotations

from pathlib import Path

from . import workbench_root


def allowlist_notices(projects) -> tuple[list[str], list[str]]:
    """``(fatal, warnings)`` for one loaded allowlist; ``None`` means no gate.

    ``projects is None`` is the historical "no project allowlist configured"
    shape: the engine has no project gate at all, which is not this issue's
    subject and stays silent. A *declared* file that failed to load keeps its
    ``None`` data and is reported here.
    """
    if projects is None:
        return [], []
    snap = projects.summary()
    if not snap["valid"]:
        reason = snap["error"] or "no usable copy"
        return [f"allowlist {snap['path']} 不可用：{reason}（没有任何项目被允许）"], []
    warnings = []
    if snap["using_previous"]:
        warnings.append(f"allowlist 仍是上一份可用副本（{snap['error']}）："
                        f"改好的文件没有被接受")
    if not snap["projects"]:
        # Legal, and it means "zero projects may be dispatched" — so the round
        # is silent for a reason the reader has to be told.
        warnings.append(f"allowlist {snap['path']} 零项目：没有任何项目被允许调度"
                        f"（空表合法，但这意味着本轮不会处理任何单）")
    warnings.extend(_bad_project_dirs(projects, snap["projects"]))
    return [], warnings


def _bad_project_dirs(projects, names) -> list[str]:
    """Projects whose declared ``cwd`` does not exist — S5, unreported before.

    ``allowlist.validate`` checks that ``cwd`` is a non-empty string; nothing
    checked that the directory is there, and ``doctor`` reported the whole file
    as ``allowlist ok``. A typo in one project's directory is then invisible
    until somebody asks why sessions never start (``dispatch_cli --cwd``).

    A warning, not a failure: ``cwd`` is not read by the engine's round, and
    refusing a whole deployment over a row it does not use would trade one
    silent fault for a loud false one. Relative values are judged against the
    process's working directory, which is where a relative value points.
    """
    data = getattr(projects, "data", None) or {}
    rows = data.get("projects") or {}
    out = []
    for name in names:
        raw = str((rows.get(name) or {}).get("cwd") or "").strip()
        if not raw:
            continue
        if not Path(raw).expanduser().is_dir():
            out.append(f"项目 {name!r} 的 cwd 不存在：{raw}"
                       f"（本引擎不读它，但按它启动的会话会失败）")
    return out


def root_notice(runtime_root=None) -> list[str]:
    """A WARN when the deployment's workbench root had to be inferred.

    The inference must start where ``inspect`` starts — the **deployment's**
    runtime root (``paths.state_dir``, else this checkout's default) — and not
    at this process's ``--state-dir``. That difference is the S4 bug supervisor
    caught: with an isolated ``--state-dir`` the run path had no evidence to
    infer *from*, so it stayed silent while ``inspect`` — which asks the
    deployment, not the run — printed the warning. S4 is a fact about the
    deployment ("this workbench is not declared"), so an isolated state dir must
    not be able to hide it.

    ``runtime_root`` stays accepted for a caller that already knows the
    deployment's root; ``None`` asks ``agent_config`` for it. A missing root is
    **not** reported: the engine does not need a workbench root to run a round,
    and inventing a failure on a path that worked is not this issue's subject.
    """
    try:
        resolved, source = workbench_root.resolve_root(
            None,
            inferred=workbench_root.infer_from_runtime(
                runtime_root or _deployment_runtime_root(),
                checkout=workbench_root.CHECKOUT))
    except workbench_root.WorkbenchRootMissing:
        return []
    if source != "inferred":
        return []
    return [workbench_root.inferred_warning(resolved)]


def _deployment_runtime_root() -> str:
    """Where this *deployment* would write — ``inspect``'s own input.

    Imported lazily and raising ``WorkbenchRootMissing`` upward on purpose: the
    callers already treat "no root" as "nothing to say", and a bare checkout
    with no private file legitimately has none.
    """
    from . import agent_config

    return agent_config.runtime_root_hint()


def preflight(projects, *, runtime_root=None) -> dict:
    """``{"fatal": [...], "warnings": [...]}``; empty lists mean "say nothing"."""
    fatal, warnings = allowlist_notices(projects)
    warnings.extend(root_notice(runtime_root))
    return {"fatal": fatal, "warnings": warnings}
