"""Turn ``--profile <role> [--project <name>]`` into a validated model triple (#162).

Why this module exists
----------------------
:mod:`super_agent.dispatch_cli` is the dispatcher: it resolves a port, creates a
session, submits a prompt, waits for the turn. Reading the model profile table
and answering "is this role's model usable" touches no session state, and it is
the same kind of subject :mod:`super_agent.dispatch_catalog` already owns for
``--model``. Leaving it in the dispatcher would have grown a file that
``worker.md`` §3.1.1 asks to shrink, for a function that has no business there.

The exception is *not* defined here, deliberately: ``DispatchError`` is the
dispatcher's contract with its caller -- its exit code, its catch site. This
module raises :class:`ProfileError` with a finished sentence, and the dispatcher
re-raises its own type so one failure keeps one identity.
"""
from __future__ import annotations

from . import dispatch_catalog, model_profile_table, pick_worker_model

#: Flags that name the model directly. ``--profile`` and any of these together
#: would mean two sources for one value, so the pair is refused rather than
#: silently preferring one.
DIRECT_FLAGS = ("provider", "model", "effort")


class ProfileError(RuntimeError):
    """The profile cannot be turned into a usable triple. Message is final."""


def clash(args) -> str:
    """The flags that conflict with ``--profile``, or ``""``."""
    given = [f"--{flag}" for flag in DIRECT_FLAGS
             if str(getattr(args, flag, "") or "").strip()]
    return "/".join(given)


def require_project(args, error=ProfileError) -> None:
    """``--project`` alone changes nothing, so it is refused rather than ignored.

    The caller must invoke this **before** deciding which model branch to take.
    It used to be called only from :func:`enter`, which runs solely when
    ``--profile`` is given -- so the combination this guard exists for (project
    given, profile absent) skipped the branch entirely and the dispatch ran on
    the global model with no word said (QA cid 7328983185, P0).

    ``error`` is the caller's exception class for the same reason :func:`enter`
    takes one: ``DispatchError`` is the dispatcher's contract with its exit code.
    """
    if str(getattr(args, "project", "") or "").strip() and not str(
            getattr(args, "profile", "") or "").strip():
        raise error("--project 只与 --profile 一起用；单独给项目名不改变选模型")


def resolve(role: str, project: str, catalog: dispatch_catalog.Catalog, *,
            derived: bool = False) -> tuple[tuple[str, str, str], str]:
    """``((provider, model, effort), source)`` from the table, catalog-validated.

    ``derived`` marks a project key the dispatcher inferred from the session
    directory: an undeclared inferred key is not a typo, so it is dropped and the
    global profile answers. That drop is **not silent** -- the caller gets
    ``source == "config"`` for a key it named and must say so, because "the PM
    forgot ``--project``" is exactly the failure this issue is about. An explicit
    key must be declared (#162 判据 5).

    The chosen pair still goes through :func:`dispatch_catalog.resolve`, so an
    undeclared model or a wrong effort is the same loud refusal a hand-written
    ``--model`` gets. Skipping that step would let the table name a model the
    provider does not serve, and the failure would surface as a dead turn.
    """
    table = pick_worker_model.load_profiles()
    try:
        prof, source = model_profile_table.pick(table, role, project, lenient=derived)
    except model_profile_table.UnknownProject as exc:
        raise ProfileError(str(exc)) from None
    try:
        triple = dispatch_catalog.resolve(pick_worker_model.PROVIDER, prof["model"],
                                          prof["effort"], catalog)
    except dispatch_catalog.CatalogError as exc:
        raise ProfileError(f"角色 `{role}` 的画像不可用：{exc}") from None
    return triple, source


def enter(args, catalog: dispatch_catalog.Catalog, error) -> tuple[str, str, str]:
    """Resolve ``--profile [--project]`` from parsed args; raise ``error`` on refusal.

    ``error`` is the caller's exception class (``DispatchError``), passed in
    rather than imported: that type is the dispatcher's contract with its exit
    code, and a shared module raising its own type would give one failure two
    identities. The caller keeps the catch site, this module owns the sentences.

    Sets ``args.project_warning`` when a *derived* project key fell back to the
    global profile. The caller prints it, because "the PM forgot ``--project``"
    and "this project has no override" would otherwise look identical at
    dispatch time -- the silent mis-model this issue exists to remove.
    """
    require_project(args, error)
    clash_flags = clash(args)
    if clash_flags:
        raise error(f"--profile 与 {clash_flags} 同时给了：模型只能有一个真源。"
                    f"要按角色定就用 --profile，要指定具体模型就别给 --profile")
    derived = bool(getattr(args, "project_derived", False))
    try:
        triple, source = resolve(str(args.profile).strip(),
                                 str(args.project or "").strip(), catalog,
                                 derived=derived)
    except ProfileError as exc:
        raise error(str(exc)) from None
    if derived and source != "project":
        args.project_warning = (
            f"项目 `{args.project}` 在画像表里没有覆盖，角色 `{args.profile}` "
            f"用的是全局画像（source={source}）；要按项目定就在表里登记 projects."
            f"{args.project}.profiles.{args.profile}")
    return triple


__all__ = ["DIRECT_FLAGS", "ProfileError", "clash", "enter", "require_project",
           "resolve"]
