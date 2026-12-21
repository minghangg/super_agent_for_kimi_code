"""v3 path bindings: values that name a place without naming a machine (P2-2).

Why this module exists
----------------------
A migrated deployment used to be described by relative paths
(:mod:`super_agent.workbench_migration_paths`), which is enough for the private
document and wrong for everything that hangs off it: a project's ``cwd`` is
outside the workbench root, and a relative value would resolve against the
checkout rather than against the project. v3 replaces those values with
**bindings** -- symbolic names the new deployment resolves itself::

    root://                     the deployment root
    root://data                 a place under it
    project://<key>/cwd         the project's execution directory
    project://<key>/rules       its rule layer
    project://<key>/runtime     its runtime state
    session://root              where long-lived sessions are created

A binding cannot carry an old machine's path, so §6's "no old absolute path"
criterion holds by construction rather than by a grep.

Two modes, never mixed
----------------------
A document with ``schema_version >= 3`` is **v3** and every path leaf is either
a binding or gets bound here. A document without bindings is **legacy** and goes
to :func:`workbench_migration_paths.rewrite_document` unchanged -- the old rule
is right for its shape, and applying two rules to one document is how a value
gets rewritten twice. A document below v3 that already carries a binding is
**mixed** and is refused: the operator has to pick one shape.

What is refused here
--------------------
``../`` segments, absolute paths inside a binding (``root://C:/x``), a project
key that is itself a path, and a ``root://`` subpath that resolves through a
symbolic link to somewhere outside the new root. Each is a way a binding could
name a place it does not own, which is the one thing a symbolic name must not do.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import deployment_paths as paths
from . import workbench_migration_paths as legacy

#: The binding grammar and the binding -> path rule live in
#: :mod:`super_agent.deployment_paths`, beside the target resolution they feed;
#: they are re-exported here because this module's callers and its own rule name
#: them (``parse``, ``is_binding``, ``bind_path``, ``escapes``).
BINDING_REQUIRED = paths.BINDING_REQUIRED
PROJECT_FIELDS = paths.PROJECT_FIELDS
SCHEMES = paths.SCHEMES
SESSION_TARGETS = paths.SESSION_TARGETS
V3 = paths.V3
bind_path = paths.bind_path
escapes = paths.escapes
is_binding = paths.is_binding
key_problem = paths.key_problem
parse = paths.parse
rel_problem = paths.rel_problem
is_absolute = paths.is_absolute
normalize = paths.normalize

def materialize(doc, *, root, projects, overrides=None) -> dict:
    """A copy of ``doc`` with every binding replaced by its target path.

    The resolution (and its refusals) live in
    :mod:`super_agent.deployment_paths`: this name is the public entry point a
    caller of :func:`rewrite_package` already has, and it is the same rule that
    materialises a project spec.
    """
    return paths.materialize(doc, root=root, projects=projects,
                             overrides=overrides)


def rewrite(doc, *, source_root, projects, session_root="", root=None,
            pinned=None) -> dict:
    """Bind every path leaf of a v3 document; return the audit record.

    ``root`` is the **new** deployment root, used only to answer whether a
    ``root://`` subpath escapes it through a symbolic link. The document is not
    mutated: the copy is returned so the caller decides when a value reaches disk.

    An absolute value nothing owns is reported as unresolved, and the *leaf* is
    what decides whether that blocks: a ``cwd``/session/runtime root left absolute
    points the new deployment at the old machine, while a path on a key outside
    :data:`BINDING_REQUIRED` is a value the operator still has to decide about but
    that does not decide the deployment.
    """
    out = json.loads(json.dumps(doc))
    changes: list[dict] = []
    unresolved: list[dict] = []
    errors: list[dict] = []
    pinned = pinned or {}
    for dotted, raw in legacy.walk(doc):
        value = str(raw or "").strip()
        if not value:
            continue
        if _pinned_key(dotted, pinned):
            continue
        if is_binding(value):
            _check_binding(dotted, value, root, errors)
            continue
        if not is_absolute(value):
            continue
        token = bind_path(value, source_root=source_root, projects=projects,
                          session_root=session_root)
        if token:
            _assign(out, dotted, token)
            changes.append({"key": dotted, "before": raw, "after": token,
                            "rule": "bound"})
            continue
        leaf = dotted.rsplit(".", 1)[-1]
        unresolved.append({
            "key": dotted, "value": raw, "binding_required": leaf in BINDING_REQUIRED,
            "detail": "绝对路径不归 root://、project:// 或 session:// 所有"})
    return {"doc": out, "changes": changes, "unresolved": unresolved,
            "errors": errors}


def rewrite_package(docs: dict, *, source_root, projects, session_root: str = "",
                    target_root=None, root=None, overrides=None) -> dict:
    """Rewrite every document of a package under **one** rule; audit the result.

    ``docs`` is ``rel -> document``. The mode is the deployment's, read from the
    private document: the allowlist carries its own ``schema_version`` (1, for its
    project table), and reading that as "a legacy document" would send one file
    down the old rule while the rest of the package was bound.

    A document that disagrees with the deployment's mode is refused, not
    rewritten: applying both rules to one package is how a value gets rewritten
    twice, and the operator has to pick one shape.

    ``overrides`` is ``{dotted suffix: new absolute path}`` -- ``rust.cwd``,
    ``sessions_dir`` -- and it is applied **after** the mode's own rule, to both
    modes. An override is the operator saying where a value now belongs, so it
    wins over anything the package recorded; the value it produces is a
    ``root://`` binding when the new directory sits inside the target and a
    literal absolute path when it does not (a project's ``cwd`` is allowed to be
    outside the workbench root -- that is what makes it a project).

    After the mode's rule and the overrides, every document is
    :func:`materialize`\\ d: the bindings become the target's absolute paths, so
    what is returned is what a restore writes -- no ``root://`` survives. A
    binding the target cannot answer is a structured error and that document is
    left out of ``documents`` entirely, never written half-materialised.
    """
    rule = "v3" if (docs.get("config/agent.json") or {}).get(
        "schema_version", 0) >= V3 else "legacy"
    out = {"documents": {}, "touched": set(), "changes": [], "unresolved": [],
           "errors": [], "warnings": [], "mode": rule}
    for rel in sorted(docs):
        doc = docs[rel]
        found = mode(doc)
        if found == "mixed" or (rule == "legacy" and found == "v3"):
            out["errors"].append(f"{rel} 与部署的 {rule} 规则不一致：两套规则不混用")
            continue
        one = (rewrite(doc, source_root=source_root, projects=projects,
                       session_root=session_root, root=root,
                       pinned=dict(overrides or {})) if rule == "v3"
               else legacy.rewrite_document(doc, source_root=source_root,
                                            target_root=target_root,
                                            pinned=dict(overrides or {})))
        out["errors"].extend(f"{rel}: {e['problem']}"
                             for e in one.get("errors") or [])
        out["warnings"].extend(f"{rel}: {line}"
                               for line in one.get("warnings") or [])
        if overrides:
            applied = apply_overrides(one["doc"], overrides)
            one["doc"] = applied["doc"]
            one["changes"].extend(applied["changes"])
        try:
            one["doc"] = materialize(one["doc"], root=root, projects=projects,
                                     overrides=overrides)
        except paths.Unmaterialized as exc:
            # A half-materialised document is worse than none: it holds a target
            # path here and a protocol there, and the next read cannot tell which.
            out["errors"].append({"file": rel, "key": exc.key, "value": exc.value,
                                  "problem": exc.reason})
            continue
        paths.finalize(one["changes"], one["doc"])
        out["documents"][rel] = one["doc"]
        if one["changes"]:
            out["touched"].add(rel)
        out["changes"].extend(dict(row, file=rel) for row in one["changes"])
        out["unresolved"].extend(dict(row, file=rel) for row in one["unresolved"])
    return out


def _pinned_key(dotted: str, pinned: dict) -> bool:
    """True when ``dotted`` is a leaf an override already answers, so the rewrite
    must not bind it first: two audit rows for one value reports a move the
    operator never made."""
    return any(dotted == key or dotted.endswith("." + key) for key in pinned)


def apply_overrides(doc: dict, overrides: dict, *, root=None) -> dict:
    """Set every leaf an override names to its new value; audit the change.

    Matching is by **suffix**, so ``rust.cwd`` finds ``projects.rust.cwd`` and
    ``sessions_dir`` finds ``paths.sessions_dir``: the operator names the fact,
    not the document's nesting. A value inside ``root`` becomes ``root://<rel>``
    so it follows the deployment; one outside stays literal, because that is
    where the operator said it is.
    """
    changes: list[dict] = []
    for key in sorted(overrides or {}):
        new = str(overrides[key])
        for dotted in _matching(doc, key):
            value = bind_path(new, source_root=root, projects={},
                              session_root="") if root else ""
            value = value or new
            before = _get(doc, dotted)
            if before == value:
                continue
            _assign(doc, dotted, value)
            changes.append({"key": dotted, "before": before, "after": value,
                            "rule": "override"})
    return {"doc": doc, "changes": changes}


def _matching(doc, key: str) -> list[str]:
    """Dotted leaves whose path ends with ``key`` (``rust.cwd``, ``sessions_dir``)."""
    suffix = "." + str(key).strip(".")
    return [dotted for dotted, _value in legacy.walk(doc)
            if dotted == key or dotted.endswith(suffix)]


def _get(doc: dict, dotted: str):
    node = doc
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def mode(doc) -> str:
    """``"v3"``, ``"legacy"`` or ``"mixed"`` for one document."""
    version = doc.get("schema_version") if isinstance(doc, dict) else None
    found = any(is_binding(value) for _key, value in legacy.walk(doc))
    if isinstance(version, int) and version >= V3:
        return "v3"
    return "mixed" if found else "legacy"


def _check_binding(dotted: str, value: str, root, errors: list[dict]) -> None:
    """Append an error when a binding is malformed or escapes ``root``."""
    binding, problem = parse(value)
    if problem:
        errors.append({"key": dotted, "value": value, "problem": problem})
        return
    if (root and binding["scheme"] == "root" and binding["rel"]
            and escapes(Path(root) / binding["rel"], root)):
        errors.append({"key": dotted, "value": value,
                       "problem": "绑定经符号链接越出新根"})


def _assign(doc: dict, dotted: str, value) -> None:
    node = doc
    parts = dotted.split(".")
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value


__all__ = [
    "BINDING_REQUIRED",
    "PROJECT_FIELDS",
    "SCHEMES",
    "SESSION_TARGETS",
    "V3",
    "apply_overrides",
    "bind_path",
    "escapes",
    "is_binding",
    "key_problem",
    "materialize",
    "mode",
    "parse",
    "rel_problem",
    "rewrite",
    "rewrite_package",
]
