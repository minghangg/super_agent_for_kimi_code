"""Typed parsing of configuration browser forms (V4 §6.1)."""
from __future__ import annotations

import json
from urllib.parse import parse_qs

from . import workbench_config_capabilities as caps

_TRUE = ("1", "true", "on", "yes")
_FALSE = ("0", "false", "off", "no", "none")


def first(form, name: str) -> str:
    """One scalar value from a form mapping (list values -> first)."""
    value = form.get(name)
    if isinstance(value, (list, tuple)):
        return str(value[0]) if value else ""
    return "" if value is None else str(value)


def all_values(form, name: str) -> list[str]:
    value = form.get(name)
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value]
    return [] if value is None else [str(value)]


def _lookup(form: dict, name: str) -> tuple[bool, str]:
    for key in (name, name.replace(".", "_")):
        if key in form:
            value = first(form, key)
            if value.strip() != "":
                return True, value
    return False, ""


def _bool(raw: str) -> tuple[object, str]:
    text = raw.strip().lower()
    if text in _TRUE:
        return True, ""
    if text in _FALSE:
        return False, ""
    return raw, f"不是布尔值：{raw!r}"


def _parse_value(spec: dict, raw: str) -> tuple[object, str]:
    kind = spec.get("type", "str")
    text = raw.strip() if kind not in ("textarea", "password", "str") else raw
    if kind in ("int",):
        try:
            return int(text), ""
        except ValueError:
            return None, f"不是整数：{raw!r}"
    if kind == "float":
        try:
            return float(text), ""
        except ValueError:
            return None, f"不是数字：{raw!r}"
    if kind == "bool":
        return _bool(raw)
    if kind == "onoff":
        low = raw.strip().lower()
        if low in _TRUE:
            return True, ""
        if low in _FALSE:
            return False, ""
        return raw.strip(), ""
    if kind == "list_str":
        return [item.strip() for item in raw.split(",") if item.strip()], ""
    if kind == "list_int":
        out = []
        for item in raw.split(","):
            if not item.strip():
                continue
            try:
                out.append(int(item.strip()))
            except ValueError:
                return None, f"列表项不是整数：{item!r}"
        return out, ""
    if kind == "json_or_str":
        stripped = raw.strip()
        if stripped.startswith(("{", "[")):
            try:
                return json.loads(stripped), ""
            except ValueError as exc:
                return None, f"不是合法 JSON：{exc}"
        return stripped, ""
    if kind == "choice":
        choices = spec.get("choices") or []
        if choices and text not in choices:
            return None, f"只能是 {'/'.join(choices)}，实际 {text!r}"
        return text, ""
    if kind == "textarea":
        return raw, ""
    return raw, ""


def _json_obj(raw: str, label: str) -> tuple[dict | None, str]:
    try:
        data = json.loads(raw)
    except ValueError as exc:
        return None, f"{label} 不是合法 JSON：{exc}"
    if not isinstance(data, dict):
        return None, f"{label} 应是 JSON 对象"
    return data, ""


def _import_flags(specs: list[dict], form: dict) -> dict:
    out = {}
    names = {"include_sensitive", "allow_legacy_v2", "confirm_sensitive_overwrite",
             "confirm_credential_change", "repo", "remap", "deletions",
             "package_path", "upload_id"}
    for spec in specs:
        name = spec["name"]
        if name not in names:
            continue
        hit, raw = _lookup(form, name)
        if not hit:
            continue
        value, problem = _parse_value(spec, raw)
        if problem:
            out["_error"] = f"{name}: {problem}"
            return out
        out[name] = value
    return out


def typed_body(operation: str, form: dict) -> tuple[dict, list[str]]:
    """``(body, errors)``: parse one submitted form into the planner's body."""
    specs = caps.fields(operation)
    errors: list[str] = []
    if operation in ("config_import", "ledger_import", "rules_import"):
        return _import_body(operation, specs, form)
    body = {}
    for spec in specs:
        name = spec["name"]
        hit, raw = _lookup(form, name)
        if not hit:
            continue
        value, problem = _parse_value(spec, raw)
        if problem:
            errors.append(f"{name}: {problem}")
            continue
        body[name] = value
    return body, errors


def _import_body(operation: str, specs: list[dict], form: dict) -> tuple[dict, list[str]]:
    flags = _import_flags(specs, form)
    if flags.pop("_error", ""):
        return {}, [flags.pop("_error", "字段解析失败")]
    path_like = {key: flags.pop(key) for key in ("package_path", "upload_id")
                 if key in flags}
    if operation == "config_import":
        package_raw = first(form, "package")
        if package_raw.strip():
            data, problem = _json_obj(package_raw, "package")
            if problem:
                return {}, [problem]
            return {**data, **flags, **path_like}, []
        json_fields = {}
        for key in ("files", "auth", "rules"):
            raw = first(form, key)
            if raw.strip():
                data, problem = _json_obj(raw, key)
                if problem:
                    return {}, [problem]
                json_fields[key] = data
        if json_fields or path_like:
            if "rules" in json_fields and "rules" not in path_like:
                pass
            return {**json_fields, **flags, **path_like}, []
        return {**flags, **path_like}, []
    if operation == "ledger_import":
        text = first(form, "text")
        body = {**flags, **path_like}
        if text.strip():
            body["text"] = text
        return body, []
    raw = first(form, "rules")
    body = {**flags, **path_like}
    if raw.strip():
        data, problem = _json_obj(raw, "rules")
        if problem:
            return {}, [problem]
        body["rules"] = data
    return body, []


def parse_query(raw: bytes) -> dict:
    """``application/x-www-form-urlencoded`` -> ``{name: [values]}``."""
    return parse_qs(raw.decode("utf-8", "replace"), keep_blank_values=True)


__all__ = ["all_values", "first", "parse_query", "typed_body"]
