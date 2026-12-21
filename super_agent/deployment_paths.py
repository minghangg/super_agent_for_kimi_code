"""What a packaged value or member resolves to in the **target** (P2-2).

Why this module exists
----------------------
A package describes a deployment with bindings (``root://``, ``project://<key>/…``,
``session://root``) and with member paths relative to its own layout. Both are
answers about the *source*; an import needs the answer about the *target*: an
absolute path this machine can open, and a landing place inside the target root.
Both are pure, both are shared by the preview and the writer, and both pushed
:mod:`super_agent.deployment_bindings` and :mod:`super_agent.deployment_preview`
past the 300-logic-line target -- so the resolution lives here and the two
modules keep the entry points an operator and a caller already use.

What is refused, and why
------------------------
* a binding the target cannot answer -- a ``project://<key>/cwd`` needs the
  operator's ``--remap``, ``session://root`` needs ``--session-root``, and
  guessing the old machine's path is the defect v3 exists to remove. Each is an
  :class:`Unmaterialized` naming the leaf, never a silently kept token.
* a member path that leaves the target (``..``, a drive letter, a leading
  separator, or a symlink that resolves outside). The manifest is a document an
  operator can edit, so a traversal entry is a write outside the target root.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import deployment_manifest as manifest_mod
from . import workbench_migration_paths as legacy
from .workbench_backup_paths import escape_reason, is_absolute, normalize
from .workbench_result import result

#: Payload directory the P2-1 writer puts the control plane under.
CONTROL_PREFIX = "control/"


class Unmaterialized(ValueError):
    """A binding the target deployment cannot answer; ``key`` names the leaf."""

    def __init__(self, key: str, value, reason: str):
        super().__init__(f"{key}={value}: {reason}")
        self.key, self.value, self.reason = key, value, reason


#: The schemes a v3 value may carry.
SCHEMES = ("root", "project", "session")

#: The three places a project owns, in the order a rewrite names them.
PROJECT_FIELDS = ("cwd", "rules", "runtime")

#: The one target ``session://`` has: the shared session root.
SESSION_TARGETS = ("root",)

#: Leaves that **must** end up bound or relative. An absolute value here is the
#: "cwd/session/runtime 未 remap" case the task card refuses whole.
BINDING_REQUIRED = frozenset({"cwd", "runtime_root", "runtime_dir",
                              "sessions_dir", "session_root"})

#: Schema version at which a document is read as v3.
V3 = 3


def is_binding(value) -> bool:
    """True when ``value`` is spelled as one of :data:`SCHEMES`."""
    text = str(value or "").strip()
    scheme, sep, _rest = text.partition("://")
    return bool(sep) and scheme in SCHEMES


def parse(value) -> tuple[dict | None, str]:
    """``(binding, problem)`` for a binding value; ``(None, "")`` when it is not one."""
    text = str(value or "").strip()
    scheme, sep, rest = text.partition("://")
    if not sep or scheme not in SCHEMES:
        return None, ""
    if scheme == "root":
        problem = rel_problem(rest)
        return (None, problem) if problem else ({"scheme": "root",
                                                "rel": normalize(rest)}, "")
    if scheme == "session":
        if rest not in SESSION_TARGETS:
            return None, f"session:// 只接受 {'/'.join(SESSION_TARGETS)}，实际 {rest!r}"
        return {"scheme": "session", "target": rest}, ""
    key, sep2, field = rest.partition("/")
    if not sep2 or field not in PROJECT_FIELDS:
        return None, (f"project:// 需要 <key>/{'|'.join(PROJECT_FIELDS)}，"
                      f"实际 {rest!r}")
    problem = key_problem(key)
    return (None, problem) if problem else ({"scheme": "project", "key": key,
                                             "field": field}, "")


def rel_problem(rel) -> str:
    """Why ``rel`` may not be a ``root://`` subpath; ``""`` when it may."""
    text = normalize(rel)
    if not text:
        return ""
    if is_absolute(text):
        return f"绑定路径是绝对路径：{rel!r}"
    if any(part == ".." for part in text.split("/")):
        return f"绑定路径含 .. 段：{rel!r}"
    return ""


def key_problem(key) -> str:
    """Why ``key`` may not name a project; ``""`` when it may."""
    text = str(key or "")
    if not text:
        return "project:// 缺少项目键"
    if text in (".", "..") or "/" in text or "\\" in text or is_absolute(text):
        return f"项目键不能是路径：{text!r}"
    return ""


def escapes(path, root) -> bool:
    """True when ``path`` resolves outside ``root`` (a symbolic-link escape)."""
    try:
        real, base = Path(path).resolve(), Path(root).resolve()
    except (OSError, RuntimeError):
        return False
    return real != base and base not in real.parents


def resolve_all(node: dict, prefix: str, root, projects, over) -> None:
    """Resolve every string leaf of ``node`` that is spelled as a binding."""
    for name in sorted(node):
        dotted = f"{prefix}.{name}" if prefix else str(name)
        value = node[name]
        if isinstance(value, dict):
            resolve_all(value, dotted, root, projects, over)
        elif isinstance(value, str) and "://" in value:
            node[name] = _place(dotted, value.strip(), root, projects, over)
        elif isinstance(value, list) and any(is_binding(item)
                                             for item in value):
            raise Unmaterialized(dotted, value, "列表里的协议值无法逐项绑定")


def _place(dotted: str, text: str, root, projects: dict, over: dict) -> str:
    """The absolute path ``text`` names, or :class:`Unmaterialized`."""
    binding, problem = parse(text)
    if problem:
        raise Unmaterialized(dotted, text, problem)
    if binding is None:
        scheme = text.partition("://")[0]
        if scheme not in SCHEMES and scheme not in ("http", "https"):
            raise Unmaterialized(dotted, text, f"不支持的协议 {scheme}://")
        return text
    if binding["scheme"] == "session":
        return _answered(dotted, text, over, "sessions_dir")
    if binding["scheme"] == "root":
        base = _target_root(dotted, text, root)
        return str(base / binding["rel"]) if binding["rel"] else str(base)
    key, field = binding["key"], binding["field"]
    if key not in projects:
        raise Unmaterialized(dotted, text, f"未知项目键 {key!r}")
    if field == "cwd":
        return _answered(dotted, text, over, f"{key}.cwd")
    return str(_target_root(dotted, text, root) / "projects" / key / field)


def _answered(dotted: str, text: str, over: dict, key: str) -> str:
    """The absolute override ``key`` names, or :class:`Unmaterialized`."""
    value = str(over.get(key) or "").strip()
    if not is_absolute(value):
        raise Unmaterialized(dotted, text,
                             f"缺少或非绝对的覆盖 {key}（--remap {key}=<目录>）")
    return str(Path(value))


def _target_root(dotted: str, text: str, root) -> Path:
    """``root`` as a path, or :class:`Unmaterialized` when it is not absolute."""
    if not is_absolute(root):
        raise Unmaterialized(dotted, text, f"需要绝对目标根，实际 {root!r}")
    return Path(str(root))


def bind_path(value, *, source_root, projects, session_root="") -> str:
    """The binding for an absolute path, or ``""`` when nothing owns it.

    Most specific first: the session root, then each project's three places, then
    "under the source root". The order matters because a project's ``cwd`` may sit
    under the workbench root, and the project binding is the answer that survives
    a move of the project alone.
    """
    text = str(value or "").strip()
    if not text or not is_absolute(text):
        return ""
    if session_root and _same(text, session_root):
        return "session://root"
    for key in sorted(projects or {}):
        entry = projects[key] or {}
        for field in PROJECT_FIELDS:
            target = str(entry.get(field) or "").strip()
            if target and _same(text, target):
                return f"project://{key}/{field}"
    if source_root and _same(text, source_root):
        return "root://"
    rel = legacy.relative_to(text, source_root) if source_root else ""
    if not rel:
        return ""
    for key in sorted(projects or {}):
        for field in PROJECT_FIELDS:
            target = str((projects[key] or {}).get(field) or "").strip()
            inner = legacy.relative_to(target, source_root) if target else ""
            if inner and (rel == inner or rel.startswith(inner + "/")):
                return f"project://{key}/{field}"
    return f"root://{rel}"


def _same(left, right) -> bool:
    """True when two paths name one place on this platform."""
    return _key(left) == _key(right)


def _key(path) -> str:
    text = str(path or "").strip().replace("\\", "/").rstrip("/")
    return os.path.normcase(text).replace("\\", "/")


def copy(doc):
    """A deep copy, so resolving never mutates the caller's document."""
    return json.loads(json.dumps(doc))


def bind_spec(doc: dict, key: str) -> dict:
    """Spell a project spec's two path leaves as bindings, in place.

    The spec is written by the export with the source machine's absolute paths;
    its ``cwd`` follows the operator's remap and its ``rules_root`` lands with the
    project's rules, so both become ``project://<key>/…`` first.
    """
    for field, name in (("cwd", "cwd"), ("rules_root", "rules")):
        value = doc.get(field)
        if isinstance(value, str) and value.strip():
            doc[field] = f"project://{key}/{name}"
    return doc


def plan_specs(payload: Path, projects: dict, root, read,
               overrides=None) -> dict:
    """``{"documents", "errors"}`` for every project's ``spec.json``.

    ``read`` is the caller's document reader (``(doc, problem)``), so the package's
    bytes are still read by one module and only the resolution happens here.
    """
    documents: dict[str, dict] = {}
    errors: list = []
    for key in sorted(projects):
        rel = f"projects/{key}/spec.json"
        doc, problem = read(payload / rel)
        if problem:
            errors.append(f"{rel} {problem}")
            continue
        if doc is None:
            continue
        try:
            final = materialize(bind_spec(doc, key), root=root,
                                projects=projects, overrides=overrides)
        except Unmaterialized as exc:
            errors.append({"file": rel, "key": exc.key, "value": exc.value,
                           "problem": exc.reason})
            continue
        if final != doc:
            documents[rel] = final
    return {"documents": documents, "errors": errors}


def materialize(doc, *, root, projects, overrides=None) -> dict:
    """A copy of ``doc`` with every binding replaced by its target path.

    Kept beside :func:`plan_specs` so the spec path and the document path use one
    rule; :func:`super_agent.deployment_bindings.materialize` is the public name.
    """
    out = copy(doc)
    resolve_all(out, "", root, projects or {}, overrides or {})
    return out


def finalize(changes: list[dict], doc: dict) -> None:
    """Point each change row at the value that reaches disk, not at its binding.

    One row per value: the token is an intermediate spelling, so a second row for
    the same leaf would report a move the operator never made (``D:/old`` ->
    ``project://a/cwd`` -> ``D:/new``). The token is kept beside it as ``binding``.
    """
    for row in changes:
        final = _get(doc, row["key"])
        if final != row["after"]:
            row["binding"] = row["after"]
            row["after"] = final


def error_line(row) -> str:
    """One error as text: a structured binding refusal or a plain line."""
    if isinstance(row, dict):
        return (f"{row['file']}:{row['key']}={row['value']}"
                f"（无法落地：{row['problem']}）")
    return str(row)


def target_rel(rel: str) -> str:
    """Where a package member lands: the ``control/`` prefix is not a directory.

    The package separates the control plane from the per-project runtimes; the
    target root does not, so ``control/config/agent.json`` is written as
    ``config/agent.json`` and a project runtime keeps its own path.
    """
    return rel.removeprefix(CONTROL_PREFIX)


def verify_refusal(pkg: Path, dest: Path, checked: dict) -> dict:
    """The refusal for a package that did not verify.

    A traversal or absolute entry is answered as ``path_escape`` even though
    ``verify`` refuses it first: the operator needs to know the package names a
    place outside itself, not merely that one digest was wrong.
    """
    problems = checked.get("problems") or []
    missing = not (pkg / manifest_mod.MANIFEST_NAME).is_file()
    escape = [line for line in problems if _named_escape(line)]
    return result("deployment_preview", ok=False,
                  code="path_escape" if escape and not missing
                  else "package_invalid",
                  evidence={"package": str(pkg), "target": str(dest),
                            "verify": checked["evidence"]},
                  errors=["包未通过校验："] + problems)


def _named_escape(line: str) -> bool:
    """True when a verify problem names a path that leaves the package."""
    return bool(escape_reason(str(line).rsplit("：", 1)[-1]))


def _get(doc: dict, dotted: str):
    node = doc
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


__all__ = [
    "BINDING_REQUIRED",
    "CONTROL_PREFIX",
    "PROJECT_FIELDS",
    "SCHEMES",
    "SESSION_TARGETS",
    "V3",
    "Unmaterialized",
    "bind_path",
    "bind_spec",
    "copy",
    "error_line",
    "escapes",
    "finalize",
    "is_absolute",
    "is_binding",
    "key_problem",
    "materialize",
    "normalize",
    "parse",
    "plan_specs",
    "rel_problem",
    "resolve_all",
    "target_rel",
    "verify_refusal",
]
