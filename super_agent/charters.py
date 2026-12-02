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
``dispatch_cli.charter_for()`` before it moved here. Two things were wrong with that:

* the path came from the workbench, so a public checkout had no charter at all
  and the failure was a silent empty string;
* there was no way to keep private facts (project short names, host paths) out
  of the general charter without forking the whole file.

The rule now: **baseline always loads, supplement loads only if configured**.

    baseline   <checkout>/rules/charters/<role>.md      missing ⇒ CharterMissing
    supplement <charter.supplement_root>/<role>.md      missing ⇒ normal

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
import re
from pathlib import Path

from . import agent_config

#: Leaf names the built-in map may point at. A deployment can extend the map,
#: but a leaf that is not one of these is a configuration mistake, not a file
#: name to guess: the charter directory is flat and public.
CHARTER_DIR = "charters"

#: The contract's location inside this package. A deployment overrides it with
#: ``charter.contract_file``; the shipped copy is what a fresh clone reads.
CONTRACT_REL = Path("rules") / CHARTER_DIR / "session_contract.md"


class CharterMissing(RuntimeError):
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

    ``charter.baseline_root`` when configured, else ``<checkout>/rules/charters``.
    The fallback is a public path on purpose: a fresh clone must be able to
    create a session, and the charters ship with the package.
    """
    raw = str(agent_config.get("charter.baseline_root") or "").strip()
    if raw:
        return Path(os.path.expanduser(raw)).resolve()
    return (Path(__file__).resolve().parents[1] / "rules" / CHARTER_DIR).resolve()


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
    shipped = Path(__file__).resolve().parents[1] / CONTRACT_REL
    return str(shipped) if shipped.is_file() else ""


def repo_root() -> str:
    """Where this deployment's own role charters live; ``""`` if none.

    ``charter.repo_root`` is the workbench layer under its new name, and its
    default is the old ``charter.supplement_root``: the same directory, so a
    deployment that configured only the old key keeps reading exactly what it
    read before (#191 判据 3: factory and legacy configs see the same files).

    Relative values are anchored by ``agent_config.anchor`` -- the one rule that
    decides which directory a declared relative path belongs to (#81) -- never
    by joining to the process cwd, because the workbench root is not the git
    root and not where this command happens to run.
    """
    raw = str(agent_config.get("charter.repo_root") or "").strip()
    if not raw:
        return supplement_root()
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = agent_config.anchor(raw) / path
    return str(path.resolve())


def project_root(cwd: str = "") -> str:
    """Where one project's own role charters live; ``""`` if none.

    ``charter.project_root`` wins when set. Otherwise the answer is derived from
    the project's ``cwd`` -- ``<cwd>/.kimi/rules`` -- because a project already
    keeps its own rules there (measured: six repositories on this machine), and
    one project has one PM, so the derivation is deterministic rather than a
    guess. No ``cwd`` and no declaration means no project layer: only the roles
    that work inside a project can read one, and they always know where it is.
    """
    raw = str(agent_config.get("charter.project_root") or "").strip()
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

    The session name decides, longest prefix first, and a name that starts with
    none of them is ``repo``: the shorter layer set is the safe default, because
    reading one project's rules into a deployment-level session is the error
    that stays invisible.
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


def charter_layers(name: str, cwd: str = "") -> list[str]:
    """Every rule file this session reads, in order, with fixed positions.

    ``[contract, baseline, workbench, project]`` -- a layer with nothing to
    offer is ``""``, so ``layers[1]`` is always the baseline and ``layers[2]``
    always the workbench layer. The baseline must exist; everything else may be
    absent (#191 判据 1: 3 layers for repo-bound roles, 4 for project-bound).

    ``cwd`` is the project directory, needed only for the derived
    ``charter.project_root``. A project-bound session always has one; a
    repo-bound session has none and therefore no project layer.

    Raises :class:`CharterMissing` for the same reasons
    :func:`charter_files` always did -- an unmapped name, a missing baseline
    file, a missing baseline root. Reading a session's charter is not a place
    where "no file" may silently become "no rules".
    """
    leaf = leaf_for(name)
    if not leaf:
        raise CharterMissing(
            f"会话名 {name!r} 没有对应的章程（charter.map 未命中任何前缀）",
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
              _role_file(repo_root(), leaf),
              ""]
    if _bound_role(name) in PROJECT_BOUND:
        layers[3] = _role_file(project_root(cwd), leaf)
    return layers


def leaf_for(name: str) -> str:
    """The charter file name for a session name; ``""`` when the map has no hit.

    The map is prefix-based and ordered, longest prefix first, so
    ``pm-<project>`` wins over a bare ``pm`` entry. ``agent_config.charter_map()``
    already returns the merged (built-in + configured) table in order.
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


#: A private-workbench prefix. A path starting with this can never resolve in a
#: public clone, so it is a dead pointer by construction, not by absence.
PRIVATE_PREFIX = "lwa/"

#: Rule references in code spans, Markdown links, or plain prose. Both forms are
#: collected: a package-relative ``rules/...`` and a private ``lwa/rules/...``.
#: Absolute paths are excluded by the left boundary -- those are a private-path
#: defect for the privacy gate, not a missing-reference claim.
REF_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])((?:lwa/)?rules/[A-Za-z0-9_./-]+\.md)"
    r"(?![A-Za-z0-9_./-])"
)


def unresolved_refs(text: str, root: Path | None = None) -> list[str]:
    """Every rule reference a charter makes that this package cannot answer.

    Two defects, deliberately one function, because a reader who follows a
    pointer cannot tell them apart -- both are "the file you were told to read
    is not here":

    * **``rules/...``** -- a package-relative path whose target is absent.
      This is ISS-107: the charter shipped, the rule it named did not.
    * **``lwa/...``** -- a pointer into the private workbench. A fresh clone has
      no such directory, so the reference can never resolve. This is the shape
      that hid behind prose in ``worker.md``: it read as an ordinary path and
      no check looked at it.
    """
    root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    missing = []
    for ref in REF_RE.findall(text):
        if ref.startswith(PRIVATE_PREFIX):
            if ref not in missing:
                missing.append(ref)
        elif not (root / ref).is_file() and ref not in missing:
            missing.append(ref)
    return missing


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
