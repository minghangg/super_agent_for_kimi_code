"""Independent validator for the private agent document (agent contract).

Why this module exists
----------------------
``config.validate`` is the **engine** gate; it refuses every key the engine does
not read. Agent documents have a different schema (``agent``, ``models``,
``charter``, ``quota``, ``ctx_gate`` …), so running the engine gate over an
agent document rejected valid deployments while the loader itself accepted
typos silently (#F-01). One registry, one validator, shared by
``agent_config.load`` / ``peek``, ``workbench_service.validate`` and the config
import path.

Rules held here:

* top-level and nested keys come from one table built from the keys the code
  actually reads (``agent_config_keys`` plus the direct readers);
* a leading underscore is a comment (``_comment``) at every mapping layer;
* a missing ``schema_version`` is accepted as a legacy document with a WARN,
  a wrong or unsupported one is refused;
* the historical ``display_tz`` in an agent document is a **dead key**: it is
  accepted with a dedicated migration warning, never reported as an ordinary
  unknown key.
"""
from __future__ import annotations

import difflib
from pathlib import Path

#: Same value as ``workbench_root.SCHEMA_VERSION``. Kept local to avoid an
#: import cycle (``workbench_root`` -> ``config`` -> ``config_validation``).
SCHEMA_VERSION = 1

#: Comment keys carry prose, not configuration.
COMMENT_PREFIX = "_"

#: Sections that exist only in a deployment's private document. Used by the
#: read-only audit so a deployment can see what its private sections are.
PRIVATE_SECTIONS = ("agent", "models", "quota", "charter", "roles", "autostart",
                    "ctx_gate", "retention", "backup", "display_tz")

#: Field kinds understood by :func:`_type_problem`.
_STR = "str"
_INT = "int"
_NUMBER = "number"
_BOOL = "bool"
_LIST_STR = "list[str]"
_DICT_STR = "dict[str,str]"
_DICT = "dict"

#: The registry: a nested mapping means "an object whose keys are listed";
#: a string is a leaf kind. Every key is one an actual reader opens.
REGISTRY: dict = {
    "schema_version": _INT,
    "legacy_state_dir": _STR,
    "paths": {
        "state_dir": _STR,
        "engine_state_dir": _STR,
        "project_env_dir": _STR,
        "sessions_dir": _STR,
        "trash_root": _STR,
    },
    "github": {
        "projects": _DICT_STR,
        "projects_file": _STR,
        "allowlist_file": _STR,
        "token_env": _STR,
        "token_file": _STR,
        "project_credentials_dir": _STR,
    },
    "engine": {
        "session_archive_cmd": _STR,
        "supervisor_sid": _STR,
        "supervisor_keys": _LIST_STR,
        "lwa_root": _STR,
        "workbench_root": _STR,
        "model_profiles_path": _STR,
        "at_send": _STR,
    },
    "agent": {"session_root": _STR},
    "quota": {"config_file": _STR, "cores_dir": _STR},
    "models": {"profiles_file": _STR},
    "charter": {
        "root": _STR,
        "baseline_root": _STR,
        "supplement_root": _STR,
        "repo_root": _STR,
        "project_root": _STR,
        "contract_file": _STR,
        "project_prefixes": _DICT_STR,
        "map": _DICT_STR,
    },
    "roles": {"prefixes": _DICT_STR},
    "autostart": {"tasks": _DICT_STR},
    "ctx_gate": {"ledger_file": _STR, "sessions_file": _STR, "thresholds": "thresholds"},
    "retention": _DICT,
    "backup": _DICT,
}

#: Keys that are accepted as historical dead keys and named in a warning.
LEGACY_KEYS = {
    "display_tz": ("display_tz_legacy",
                   'agent.json 的 display_tz 是历史死键（不生效）：请写入引擎配置 '
                   'engine.json（默认 <root>/engine.json），再用 display_tz_update '
                   '或手工移除本键'),
}


def _thresholds_spec() -> dict:
    from . import ctx_gate_thresholds

    return {name: _NUMBER for name in ctx_gate_thresholds.NAMES}


def _close(name: str, known) -> str:
    match = difflib.get_close_matches(str(name).lower(), sorted(known), n=1,
                                      cutoff=0.6)
    return f"，是否指 {match[0]}" if match else ""


def _type_problem(value, kind) -> str:
    if kind == _STR:
        return "" if isinstance(value, str) else f"应为字符串，实际 {type(value).__name__}"
    if kind == _INT:
        if isinstance(value, bool) or not isinstance(value, int):
            return f"应为整数，实际 {type(value).__name__}"
        return ""
    if kind == _NUMBER:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return f"应为数字，实际 {type(value).__name__}"
        return ""
    if kind == _BOOL:
        return "" if isinstance(value, bool) else f"应为布尔值，实际 {type(value).__name__}"
    if kind == _LIST_STR:
        if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
            return "应为字符串列表"
        return ""
    if kind == _DICT_STR:
        if not isinstance(value, dict):
            return f"应为对象，实际 {type(value).__name__}"
        for key, item in value.items():
            if not isinstance(key, str) or not isinstance(item, str):
                return f"键 {key!r} 的值应为字符串"
        return ""
    if kind == _DICT:
        return "" if isinstance(value, dict) else f"应为对象，实际 {type(value).__name__}"
    return ""


def _check_map(node: dict, spec: dict, prefix: str, path: str, report: dict) -> None:
    for key, value in node.items():
        name = str(key)
        dotted = f"{prefix}.{name}" if prefix else name
        if name.startswith(COMMENT_PREFIX):
            continue
        if prefix == "" and name in LEGACY_KEYS:
            code, message = LEGACY_KEYS[name]
            report["legacy"].append({"key": name, "code": code, "message": message})
            problem = _type_problem(value, _STR)
            if problem:
                report["errors"].append(f"{path}：{name} {problem}")
            continue
        if name not in spec:
            report["unknown"].append(dotted)
            hint = _close(name, spec)
            report["errors"].append(
                f"{path}：未知配置键 {dotted}{hint}；该段允许："
                + ", ".join(sorted(spec)))
            continue
        expected = spec[name]
        if isinstance(expected, dict):
            if not isinstance(value, dict):
                report["errors"].append(
                    f"{path}：{dotted} 应为对象，实际 {type(value).__name__}")
                continue
            _check_map(value, expected, dotted, path, report)
            continue
        if expected == "thresholds":
            _check_thresholds(value, dotted, path, report)
            continue
        problem = _type_problem(value, expected)
        if problem:
            report["errors"].append(f"{path}：{dotted} {problem}")


def _check_thresholds(value, dotted: str, path: str, report: dict) -> None:
    spec = _thresholds_spec()
    if not isinstance(value, dict):
        report["errors"].append(f"{path}：{dotted} 应为对象，实际 {type(value).__name__}")
        return
    for key, item in value.items():
        name = str(key)
        if name.startswith(COMMENT_PREFIX):
            continue
        leaf = f"{dotted}.{name}"
        if name not in spec:
            report["unknown"].append(leaf)
            report["errors"].append(
                f"{path}：未知配置键 {leaf}{_close(name, spec)}；该段允许："
                + ", ".join(sorted(spec)))
            continue
        problem = _type_problem(item, spec[name])
        if problem:
            report["errors"].append(f"{path}：{leaf} {problem}")


def _schema_problem(doc: dict, path: str, report: dict) -> None:
    declared = doc.get("schema_version")
    if declared is None:
        report["warnings"].append(
            f"{path}：缺少 schema_version（按历史文档兼容接受，建议补 "
            f'"schema_version": {SCHEMA_VERSION}）')
        return
    if isinstance(declared, bool) or not isinstance(declared, int):
        report["errors"].append(
            f"{path}：schema_version 应为整数，实际是 {declared!r}")
        return
    if declared != SCHEMA_VERSION:
        report["errors"].append(
            f"{path}：schema_version={declared} 与本机支持的 {SCHEMA_VERSION} "
            "不符（高于/低于）：拒绝按当前规则解释")


def validate(doc, *, path: str | Path = "agent.json") -> dict:
    """Validate one agent document; never raises and never writes.

    Returns ``{ok, errors, warnings, unknown, legacy, private_sections,
    schema_version}``. Every error names the actual file path and the full
    dotted key path.
    """
    label = str(path)
    report = {"ok": True, "path": label, "errors": [], "warnings": [],
              "unknown": [], "legacy": [], "private_sections": [],
              "schema_version": None}
    if not isinstance(doc, dict):
        report["ok"] = False
        report["errors"].append(
            f"{label}：顶层应是 JSON 对象，实际是 {type(doc).__name__}")
        return report
    report["schema_version"] = doc.get("schema_version")
    _schema_problem(doc, label, report)
    _check_map(doc, REGISTRY, "", label, report)
    from . import workbench_retention

    scrubbed = dict(doc)
    for section in ("retention", "backup"):
        node = doc.get(section)
        if isinstance(node, dict):
            scrubbed[section] = {key: value for key, value in node.items()
                                 if not str(key).startswith(COMMENT_PREFIX)}
    retention_problem = workbench_retention.problem(scrubbed)
    if retention_problem:
        report["errors"].append(f"{label}：{retention_problem}")
    present = sorted(section for section in PRIVATE_SECTIONS
                     if section in doc and section != "display_tz")
    if isinstance(doc.get("engine"), dict) and "supervisor_keys" in doc["engine"]:
        present.append("engine.supervisor_keys")
    if isinstance(doc.get("github"), dict) and \
            "project_credentials_dir" in doc["github"]:
        present.append("github.project_credentials_dir")
    report["private_sections"] = present
    for key in doc:
        if str(key) in LEGACY_KEYS:
            report["warnings"].append(LEGACY_KEYS[str(key)][1])
    report["ok"] = not report["errors"]
    return report


def audit(doc, *, path: str | Path = "agent.json") -> dict:
    """Read-only audit for doctor/bootstrap: unknown keys, private sections,
    legacy keys — lists them without refusing the run."""
    report = validate(doc, path=path)
    report["unknown_keys"] = list(report["unknown"])
    return report


def ensure_valid(doc, *, path: str | Path, error_type=None) -> list[str]:
    """Raise ``error_type`` on the first validation failure; return warnings."""
    report = validate(doc, path=path)
    if not report["ok"]:
        message = f"{report['path']}：" + "；".join(
            line.split("：", 1)[-1] for line in report["errors"])
        if error_type is None:
            raise ValueError(message)
        raise error_type(message)
    return report["warnings"]


def warning_lines(report: dict) -> list[str]:
    """Stable ``WARN ...`` sentences for a doctor/bootstrap/page row."""
    lines = []
    for item in report.get("unknown", []):
        lines.append(f"agent 配置未知键 {item}")
    for item in report.get("legacy", []):
        lines.append(item["message"])
    for line in report.get("warnings", []):
        if not any(line in existing for existing in lines):
            lines.append(line)
    return lines


__all__ = ["COMMENT_PREFIX", "LEGACY_KEYS", "PRIVATE_SECTIONS", "REGISTRY",
           "SCHEMA_VERSION", "audit", "ensure_valid", "validate",
           "warning_lines"]
