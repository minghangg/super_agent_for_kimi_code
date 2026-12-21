"""Role charters: the ordered layers one session reads, and where they live.

Three layers, one order
-----------------------
A session reads ``contract → baseline → workbench → project``, and how far it
reads is decided by its role, not by the caller remembering to pass a flag:

* **contract** -- how any session writes (shipped with the package);
* **baseline** -- the general role charter (shipped);
* **workbench** -- this deployment's additions (``charter.repo_root``, or the
  pre-existing name ``charter.supplement_root`` for the same directory);
* **project** -- one project's own additions, read only by the roles that work
  inside that project (``worker``/``qa``/``at``/``pm``).

Layer positions are fixed and a missing layer is ``""``. That is what makes the
order auditable: ``layers[1]`` is always the baseline and ``layers[2]`` always
the workbench layer, whether or not the workbench configured one.

Why this module exists (ISS-95)
-------------------------------
Before this, the charter a fresh session read was a single file path handed to
``dispatch_cli.charter_for()`` before it moved here. The path came from the
workbench, so a public checkout had no charter at all and the failure was a
silent empty string; and there was no way to keep private facts out of the
general charter without forking the whole file.

The rule now: **baseline always loads, supplement loads only if configured**.

    baseline   <root>/rules/charters/<role>.md           missing ⇒ CharterMissing
    supplement <charter.supplement_root>/<role>.md      missing ⇒ normal

``<root>`` is whatever :mod:`super_agent.package_resources` resolves: a source
checkout while developing, the installed tree for a wheel. Both hold the same
``rules/`` tree, so the rule does not depend on which shape is running.

The asymmetry is the point. A missing baseline is a broken install: a session
that never read its charter is the 2026-11-16 failure where a worker was born
without the testing-level rules and nobody noticed. A missing supplement is
ordinary -- most deployments have none -- and must not block anything.

The two are **not** a merge: the caller reads both files and the model applies
them in order. Concatenating them here would hide which line came from where,
and the whole reason for two files is that one of them is private.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import agent_config
from . import package_resources

#: Leaf names the built-in map may point at. A deployment can extend the map,
#: but a leaf that is not one of these is a configuration mistake, not a file
#: name to guess: the charter directory is flat and public.
CHARTER_DIR = "charters"

#: The contract's location inside this package. A deployment overrides it with
#: ``charter.contract_file``; the shipped copy is what a fresh clone reads.
CONTRACT_REL = Path("rules") / CHARTER_DIR / "session_contract.md"


class CharterMissing(package_resources.InstallIncomplete):
    """A session was about to be created without its baseline charter.

    Deliberately an exception rather than an empty return: the caller must
    fail loudly. Returning "" is exactly the shape that let a worker run with
    no charter for a whole round before anyone noticed.
    """

    def __init__(self, message: str, *, name: str = "", path: str = ""):
        super().__init__(message)
        self.name = name
        self.path = path


def baseline_root() -> Path:
    """Where the general charters live.

    ``charter.baseline_root`` when configured, else the shipped tree that
    :mod:`super_agent.package_resources` resolves. That resolver answers for
    both shapes -- a source checkout and an installed wheel -- so the fallback
    is not "assume a checkout": an installed wheel that carries no ``rules/``
    reports a missing baseline instead of pointing at a directory that cannot
    exist.
    """
    raw = str(agent_config.get("charter.baseline_root") or "").strip()
    if raw:
        return Path(os.path.expanduser(raw)).resolve()
    return package_resources.rules_root() / CHARTER_DIR


def supplement_root() -> str:
    """Where this deployment's private charter additions live; ``""`` if none.

    Empty is the normal state, not an error. A relative value resolves against
    the checkout, the same rule every other path in ``agent_config`` follows.
    """
    raw = str(agent_config.get("charter.supplement_root") or "").strip()
    if not raw:
        return ""
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = agent_config.CHECKOUT / path
    return str(path.resolve())


def contract_file() -> str:
    """The session contract a fresh session reads; ``""`` when neither exists.

    ``charter.contract_file`` (explicit) first, then the copy shipped with this
    package. Never the workbench's: a public package that cannot create a
    session without a private checkout is not usable on another machine (ISS-95).

    The rule lives here because this module is what builds the **layer list**,
    and a second copy in the dispatcher is how the contract layer came to be
    lost from that list -- the key is empty in every factory configuration.

    ``""`` is a degraded but working state, not a refusal: the contract shapes
    how a session writes, not whether it can start. A missing charter is the
    fatal one.
    """
    explicit = str(agent_config.get("charter.contract_file") or "").strip()
    if explicit:
        path = Path(os.path.expanduser(explicit))
        return str(path) if path.is_file() else ""
    shipped = package_resources.root() / CONTRACT_REL
    return str(shipped) if shipped.is_file() else ""


def repo_root(raw=None) -> str:
    """Where this deployment's own role charters live; ``""`` if none.

    ``charter.repo_root`` is the workbench layer under its new name, and its
    default is the old ``charter.supplement_root``: the same directory, so a
    deployment that configured only the old key keeps reading exactly what it
    read before (#191 判据 3: factory and legacy configs see the same files).

    ``raw`` is the value to resolve; omitted means "read this process's config".
    A caller holding a **document** (the configuration page inspects any
    deployment) passes that document's value, so the answer describes the root
    it is showing rather than the one this process happens to load (#179).

    Relative values are anchored by ``agent_config.anchor`` -- the one rule that
    decides which directory a declared relative path belongs to (#81) -- never
    by joining to the process cwd, because the workbench root is not the git
    root and not where this command happens to run.
    """
    if raw is None:
        raw = str(agent_config.get("charter.repo_root") or "").strip()
        if not raw:
            return supplement_root()
    raw = str(raw or "").strip()
    if not raw:
        return ""
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = agent_config.anchor(raw) / path
    return str(path.resolve())


def project_root(cwd: str = "", raw=None) -> str:
    """Where one project's own role charters live; ``""`` if none.

    ``charter.project_root`` wins when set. Otherwise the answer is derived from
    the project's ``cwd`` -- ``<cwd>/.kimi/rules``. No ``cwd`` and no declaration
    means no project layer: only the roles that work inside a project can read
    one, and they always know where it is.

    Superseded by :class:`~super_agent.project_spec.ProjectSpec` for callers that
    have one (P3-2); kept for the legacy derivation and for the config page.
    """
    if raw is None:
        raw = str(agent_config.get("charter.project_root") or "").strip()
    raw = str(raw or "").strip()
    if raw:
        path = Path(os.path.expanduser(raw))
        if not path.is_absolute():
            path = agent_config.anchor(raw) / path
        return str(path.resolve())
    if not cwd:
        return ""
    derived = Path(os.path.expanduser(cwd)) / ".kimi" / "rules"
    return str(derived.resolve()) if derived.is_dir() else ""


#: Roles that work inside one project and therefore read the project layer.
PROJECT_BOUND = ("worker", "qa", "at", "pm")

#: Session-name prefixes that map to a project-bound role, longest first. The
#: name prefix is what decides, not the charter leaf: ``at-<project>`` maps to
#: ``analyst.md``, and an AT session that serves one project is still
#: project-bound -- the leaf alone cannot tell the two apart. ``wk`` is the other
#: alias: ``wk-*`` and ``worker-*`` are the same role under two spellings.
PROJECT_PREFIXES = (("worker", "worker"), ("wk", "worker"), ("qa", "qa"),
                    ("at", "at"), ("pm", "pm"))

#: Roles that belong to the deployment (SR/SC and its review roles). They stop
#: at the workbench layer; there is no project for them to read.
REPO_BOUND = ("supervisor", "scout", "reviewer", "auditor", "planner", "analyst")


def _bound_role(name: str) -> str:
    """``worker``/``qa``/``at``/``pm``, or ``repo`` for everything else.

    The name prefix decides; anything else is ``repo`` -- the shorter layer set
    is the safe default, because reading a project's rules into a
    deployment-level session is the error that stays invisible.
    """
    low = str(name or "").strip().lower()
    for prefix, role in PROJECT_PREFIXES:
        if low.startswith(prefix):
            return role
    return "repo"


def _role_file(root: str, leaf: str) -> str:
    """``<root>/<leaf>`` when both exist, else ``""``.

    The whole layer convention is "a directory of role files", the same shape
    ``baseline_root`` and ``supplement_root`` already have. A near miss (the
    directory exists but holds no file for this role) is not an error: the
    deployment added nothing for that role.
    """
    if not root:
        return ""
    candidate = Path(root) / leaf
    return str(candidate) if candidate.is_file() else ""


def charter_layers(name: str, cwd: str = "", *, repo=None, project=None,
                   spec=None) -> list[str]:
    """Every rule file this session reads, in order, with fixed positions.

    ``[contract, baseline, workbench, project]`` -- a layer with nothing to
    offer is ``""``, so ``layers[1]`` is always the baseline and ``layers[2]``
    always the workbench layer. The baseline must exist; everything else may be
    absent (#191 判据 1: 3 layers for repo-bound roles, 4 for project-bound).

    **Three directories, three questions** (P3-2): ``cwd`` is where the process
    runs and nothing more; ``spec`` is which project the session serves. A QA in
    the shared session root still reads its own project's ``qa.md``, because the
    layer comes from ``spec.rules_root`` and the identity from ``spec.key``.
    ``spec`` omitted keeps the old derivation from ``cwd``.

    ``repo``/``project`` are the declared roots when the caller holds a
    **document** rather than this process's config; omitted, they are resolved
    from the config. Raises :class:`CharterMissing` for an unmapped name, a
    missing baseline file, or a missing baseline root -- reading a session's
    charter is not a place where "no file" may become "no rules".
    """
    leaf = leaf_for(name)
    if not leaf:
        raise CharterMissing(
            f"会话名 {name!r} 没有对应的章程（charter.map 未命中任何前缀）" + agent_config._charter_map.prefixes_hint(agent_config.charter_map()),
            name=name)

    root = baseline_root()
    baseline = root / leaf
    if not baseline.is_file():
        raise CharterMissing(
            f"基线章程缺失：{baseline}（会话名 {name!r} → {leaf}）",
            name=name, path=str(baseline))

    contract = contract_file()
    layers = [contract,
              str(baseline),
              _role_file(repo_root(repo), leaf),
              ""]
    if _bound_role(name) in PROJECT_BOUND:
        layers[3] = project_layer(leaf, cwd, project, spec)
    return layers


def project_layer(leaf: str, cwd: str = "", project=None, spec=None) -> str:
    """The project layer: ``spec.rules_root`` when a spec is given, else ``cwd``.

    A spec with no ``rules_root`` answers ``""``: "this project declared no
    rules" is a fact the spec established. Repo-bound roles never get here.
    """
    if spec is None:
        return _role_file(project_root(cwd, project), leaf)
    root = getattr(spec, "rules_root", None)
    return _role_file(str(root) if root else "", leaf)


def leaf_for(name: str) -> str:
    """The charter file name for a session name; ``""`` when the map has no hit.

    Prefix-based and ordered longest first, so ``pm-<project>`` wins over ``pm``.
    """
    low = str(name or "").strip().lower()
    if not low:
        return ""
    for prefix, leaf in agent_config.charter_map():
        if low.startswith(prefix):
            return str(leaf or "").strip()
    return ""


def charter_for(name: str) -> str:
    """Baseline charter path for a session name; ``""`` when it does not resolve.

    The read-only answer, for callers that must not fail: ``--fetch`` and other
    inspection paths name a session they do not own, and a refusal there would
    turn "unusual name" into "tool broken". Session creation must not use this --
    it goes through :func:`charter_layers`, where a missing baseline raises
    :class:`CharterMissing` because a session without its charter is the
    2026-11-16 failure (ISS-95).
    """
    leaf = leaf_for(name)
    if not leaf:
        return ""
    path = baseline_root() / leaf
    return str(path) if path.is_file() else ""


def charter_files(name: str) -> tuple[str, str]:
    """``(baseline, supplement)`` for a session name.

    A slice of :func:`charter_layers`, kept because read-only callers --
    :func:`describe` among them -- want the two paths and nothing else. It must
    not answer from its own copy of the layer rule: ``baseline`` is always a real
    file, and the second element is ``""`` when the deployment configured no root
    or has no file for this role.

    Raises :class:`CharterMissing` when the name maps to no charter, when the
    mapped file does not exist, or when the baseline root itself is missing.
    Each of those is a broken install, and each used to be a silent empty
    string.
    """
    layers = charter_layers(name)
    return layers[1], layers[2]


def broken_charters(names) -> dict[str, list[str]]:
    """Return missing or unreadable charters and their dead rule references.

    Doctor needs the whole install picture. Skipping an absent baseline here
    would make a package with a missing charter look healthy merely because
    ``charter_files`` can raise on a different code path.
    """
    out: dict[str, list[str]] = {}
    for name in names:
        leaf = leaf_for(name)
        if not leaf:
            continue
        baseline = baseline_root() / leaf
        if not baseline.is_file():
            out[name] = [f"{baseline} (missing charter)"]
            continue
        try:
            missing = unresolved_refs(baseline.read_text(encoding="utf-8"))
        except OSError as exc:
            out[name] = [f"{baseline} (unreadable charter: {type(exc).__name__})"]
            continue
        if missing:
            out[name] = missing
    return out


#: Reference health lives in its own module since #179; re-exported here because
#: ``charters.unresolved_refs`` is what callers and the doctor line already name.
from .charter_refs import PRIVATE_PREFIX, REF_RE, unresolved_refs  # noqa: F401


def describe(name: str) -> dict:
    """Return charter and reference health without raising for broken input."""
    try:
        base, sup = charter_files(name)
    except CharterMissing as exc:
        return {"name": name, "leaf": leaf_for(name), "baseline": "",
                "supplement": "", "supplement_root": supplement_root() or "(未配置)",
                "ok": False, "error": str(exc)}
    out = {"name": name, "leaf": leaf_for(name), "baseline": base,
           "supplement": sup or "(未配置)",
           "supplement_root": supplement_root() or "(未配置)"}
    try:
        text = Path(base).read_text(encoding="utf-8")
        if sup:
            text += "\n" + Path(sup).read_text(encoding="utf-8")
    except OSError as exc:
        return {**out, "ok": False,
                "error": f"charter unreadable: {type(exc).__name__}: {exc}"}
    broken = unresolved_refs(text)
    out["ok"] = not broken
    if broken:
        out["broken_refs"] = broken
    return out
