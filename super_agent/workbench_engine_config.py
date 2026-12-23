"""Which engine config file this deployment actually runs with (engine contract).

Why this module exists
----------------------
Engine settings (ports, ``display_tz``) live in the engine config: the file the
launcher was started with via ``--config``, or ``<root>/engine.json`` when no
explicit path was given. The page used to read ``agent.json`` for ports and write
``display_tz`` there, so both showed values the engine never read (N-01/F-03).
One resolution rule for the inspection, the config-write service, the port
section and the exporter — and one redaction rule for responses.

Public responses never carry an external absolute path: the label is ``engine``
for the default file, a root-relative path for other files inside the root, and
``external:engine`` for a file outside it. The absolute path is kept only in the
internal ``_abs_path`` field, which response shaping strips.
"""
from __future__ import annotations

import contextvars
import json
from contextlib import contextmanager
from pathlib import Path

from . import workbench_root

#: The engine config a fresh workbench gets, relative to the root.
DEFAULT_NAME = "engine.json"

#: Label for the default engine file and for one outside the root.
DEFAULT_LABEL = "engine"
EXTERNAL_LABEL = "external:engine"

#: The per-call context the config service runs a planner under.
_CURRENT: contextvars.ContextVar = contextvars.ContextVar(
    "super_agent_engine_config", default=None)


def label_for(root, path) -> str:
    """The response-safe label for ``path`` relative to ``root``."""
    target = Path(path).resolve()
    base = Path(root).resolve()
    default = (base / DEFAULT_NAME).resolve()
    if target == default:
        return DEFAULT_LABEL
    try:
        return target.relative_to(base).as_posix()
    except ValueError:
        return EXTERNAL_LABEL


def read_document(path) -> tuple[dict, str]:
    """``(document, problem)`` for one engine file; missing is ``{}``."""
    target = Path(path)
    if not target.is_file():
        return {}, ""
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{target.name} 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return {}, f"{target.name} 顶层应是 JSON 对象，实际是 {type(data).__name__}"
    return data, ""


def resolve(root, *, explicit=None, source: str = "") -> dict:
    """Resolve the actual engine config file for ``root``.

    ``explicit`` is the launcher's ``--config`` (or a caller's startup path). It
    wins when present; otherwise the default is ``<root>/engine.json``. Nothing
    else is accepted — a browser cannot name a path here.
    """
    base = Path(root).resolve()
    text = str(explicit or "").strip()
    if text:
        candidate = Path(text).expanduser()
        path = candidate if candidate.is_absolute() else candidate.resolve()
        where = source or "argument"
    else:
        path = (base / DEFAULT_NAME).resolve()
        where = source or "default"
    path = path.resolve()
    doc, problem = read_document(path)
    return {
        "abs_path": str(path),
        "path": label_for(base, path),
        "label": label_for(base, path),
        "source": where,
        "exists": path.is_file(),
        "document": doc,
        "revision": workbench_root.revision(path),
        "problem": problem,
    }


def public(engine: dict | None) -> dict:
    """``engine`` without the internal absolute path (what a response may carry)."""
    out = dict(engine or {})
    out.pop("abs_path", None)
    label = out.get("label") or out.get("path") or ""
    out["path"] = label
    out["label"] = label
    return out


def from_inspect(insp: dict | None, root=None) -> dict:
    """The engine context of one inspection, or the default for ``root``."""
    evidence = (insp or {}).get("evidence") or {}
    cfg = evidence.get("engine_config")
    if isinstance(cfg, dict) and cfg.get("abs_path"):
        return dict(cfg)
    if isinstance(cfg, dict) and (cfg.get("label") or cfg.get("path")):
        out = dict(cfg)
        out["abs_path"] = ""
        out["problem"] = out.get("problem") or "engine 配置来源缺少实际路径，无法确定文件"
        return out
    base = root if root is not None else evidence.get("root")
    if base is None:
        return {"abs_path": "", "path": DEFAULT_LABEL, "label": DEFAULT_LABEL,
                "source": "", "exists": False, "document": {}, "revision": "",
                "problem": "未提供 engine 配置来源"}
    return resolve(base, source=str((cfg or {}).get("source") or ""))


def effective(document: dict | None) -> dict:
    """Defaults merged with the raw engine document (no validation, no write)."""
    import copy

    from . import config as config_mod

    def merge(base, extra):
        out = copy.deepcopy(base)
        for key, value in (extra or {}).items():
            if isinstance(value, dict) and isinstance(out.get(key), dict):
                out[key] = merge(out[key], value)
            else:
                out[key] = value
        return out

    return merge(config_mod.DEFAULTS, document or {})


def resolve_target(root, label: str, ctx: dict | None = None) -> Path:
    """The absolute target a plan label names (internal only)."""
    text = str(label or "")
    ctx = ctx or {}
    if text in (DEFAULT_LABEL, EXTERNAL_LABEL) or text == ctx.get("label"):
        if ctx.get("abs_path"):
            return Path(ctx["abs_path"])
    candidate = Path(text).expanduser()
    if candidate.is_absolute():
        return candidate
    return (Path(root) / candidate).resolve()


def redact_text(text: str, ctx: dict | None) -> str:
    """Replace an external absolute path with its safe label in a message."""
    value = str(text or "")
    ctx = ctx or {}
    abs_path = str(ctx.get("abs_path") or "")
    if not abs_path or ctx.get("label") not in (EXTERNAL_LABEL,):
        return value
    variants = {abs_path, abs_path.replace("\\", "/"), abs_path.replace("/", "\\")}
    for variant in sorted(variants, key=len, reverse=True):
        if variant:
            value = value.replace(variant, str(ctx.get("label") or EXTERNAL_LABEL))
    return value


def context(root, engine=None) -> dict:
    """The engine context for one service call (explicit, current, or default)."""
    if isinstance(engine, dict) and engine:
        if engine.get("abs_path"):
            return dict(engine)
        return from_inspect({"evidence": {"engine_config": engine}}, root=root)
    current_ctx = current()
    if current_ctx:
        return current_ctx
    return resolve(root)


def guard_errors(errors, ctx) -> list:
    return [redact_text(str(line), ctx) for line in (errors or [])]


def write_hint(root, operation: str, engine=None) -> str:
    """The CLI repair hint matching the file this operation writes."""
    ctx = context(root, engine)
    if operation == "display_tz_update":
        from . import workbench_config_display as display_ops

        return display_ops.public_hint(root, ctx)
    if operation == "legacy_ui_keys_migrate":
        from . import workbench_ui_legacy as legacy_ops

        return legacy_ops.cli_hint(root)
    return "用 CLI 修复：python -m super_agent.cli inspect --root <root>"


def append_export_paths(out: list, root) -> list:
    """Append the actual engine file to an export's ``(label, path)`` list."""
    ctx = current() or resolve(root)
    engine_path = ctx.get("abs_path")
    if engine_path and Path(engine_path).is_file():
        label = ctx.get("label") or ctx.get("path") or DEFAULT_LABEL
        if label == DEFAULT_LABEL:
            label = DEFAULT_NAME
        out.append((label, Path(engine_path)))
    return out


def export_evidence(root) -> dict:
    ctx = current() or resolve(root)
    return {"engine_config": public(ctx), "engine_source": ctx.get("source") or ""}


def current() -> dict | None:
    """The engine context of the planner being run (``None`` outside a plan)."""
    return _CURRENT.get()


@contextmanager
def use(engine: dict | None):
    """Run a planner/service block under ``engine`` (context-local)."""
    token = _CURRENT.set(engine)
    try:
        yield engine
    finally:
        _CURRENT.reset(token)


__all__ = ["DEFAULT_LABEL", "DEFAULT_NAME", "EXTERNAL_LABEL", "append_export_paths",
           "context", "current", "effective", "export_evidence", "from_inspect",
           "guard_errors", "label_for", "public", "read_document", "redact_text",
           "resolve", "resolve_target", "use", "write_hint"]
