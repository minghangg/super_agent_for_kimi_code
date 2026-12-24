"""HMAC-signed preview plans for the browser configuration routes (V4 §6.2)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from . import workbench_ui_csrf as csrf_mod

PLAN_VERSION = 1
DEFAULT_TTL_S = 900

#: Body keys that are apply-only confirmations or routing flags, never plan fields.
_CONTROL = frozenset({
    "confirm", "confirm_credential_change", "confirm_sensitive_overwrite",
    "allow_legacy_v2", "include_sensitive", "overwrite_ui", "plan_token",
    "plan_hash", "csrf", "_phase", "job_id",
})
#: Content fields replaced by a digest in the token/HTML (never the body itself).
_CONTENT = frozenset({"package", "files", "auth", "rules", "text", "rotation",
                      "token", "password"})
_SECRET = frozenset({"token", "password"})


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def _raw_fields(body: dict) -> dict:
    out = {}
    for key, value in (body or {}).items():
        if str(key).startswith("_") or key in _CONTROL:
            continue
        out[str(key)] = value
    return out


def fields_hash(body: dict) -> str:
    """Digest of the submitted fields (including sensitive values, never stored)."""
    return digest(_raw_fields(body))


def token_fields(body: dict, operation: str = "") -> dict:
    """Normalized fields safe to put in a token/HTML: content becomes digests."""
    raw = _raw_fields(body)
    if operation == "config_import" and (raw.get("upload_id") or raw.get("package_path")):
        keep = {"upload_id", "package_path", "include_sensitive", "allow_legacy_v2",
                "confirm_sensitive_overwrite", "confirm_credential_change",
                "remap", "deletions"}
        raw = {key: value for key, value in raw.items() if key in keep}
    if operation in ("ledger_import", "rules_import") and             (raw.get("upload_id") or raw.get("package_path")):
        raw = {key: value for key, value in raw.items()
               if key not in ("text", "rules")}
    out = {}
    for key, value in sorted(raw.items()):
        if key in _SECRET:
            text = str(value or "")
            out[key] = {"redacted": True,
                        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()[:16],
                        "len": len(text)}
        elif key in _CONTENT:
            blob = canonical(value)
            out[key] = {"sha256": hashlib.sha256(blob).hexdigest()[:16],
                        "bytes": len(blob)}
        else:
            out[key] = value
    return out


def _target_rows(evidence: dict, root) -> tuple[list[dict], list[dict]]:
    from . import workbench_root

    targets = []

    def revision(path_text: str) -> str:
        if not path_text:
            return ""
        try:
            from pathlib import Path

            path = Path(path_text)
            if not path.is_absolute():
                path = Path(root) / path
            return workbench_root.revision(path)
        except (OSError, ValueError):
            return ""

    primary = str(evidence.get("target") or "config/agent.json")
    primary_rev = str(evidence.get("revision_before") or "")
    if not primary_rev:
        raw_path = evidence.get("abs_path") or evidence.get("path")
        if raw_path and isinstance(raw_path, str):
            primary_rev = revision(raw_path)
    targets.append({"kind": evidence.get("kind") or "primary",
                    "target": primary, "revision_before": primary_rev})
    for item in evidence.get("members") or []:
        if not isinstance(item, dict):
            continue
        targets.append({
            "kind": str(item.get("kind") or ""),
            "target": str(item.get("target") or item.get("target_binding") or ""),
            "revision_before": str(item.get("revision_before") or ""),
        })
    for key in ("extra_files", "rules_files"):
        for item in evidence.get(key) or []:
            if not isinstance(item, dict):
                continue
            label = str(item.get("rel") or item.get("path") or "")
            rev = str(item.get("revision_before") or revision(str(item.get("path") or "")))
            targets.append({"kind": key, "target": label, "revision_before": rev})
    rows = sorted(targets, key=lambda row: (row["kind"], row["target"],
                                            row["revision_before"]))
    unique = []
    for row in rows:
        if row not in unique:
            unique.append(row)
    return unique, unique


def _diff_summary(evidence: dict) -> dict:
    rows = []
    for key in ("rows", "diff", "effective_diff", "deletions"):
        value = evidence.get(key)
        if isinstance(value, list):
            rows.extend(value)
    for item in evidence.get("members") or []:
        if isinstance(item, dict):
            rows.extend(item.get("rows") or [])
    return {"rows": len(rows), "sha256": digest(rows)}


def build_plan(operation: str, body: dict, evidence: dict, root) -> dict:
    """Canonical normalized plan bound by the signed token."""
    evidence = evidence or {}
    targets, revisions = _target_rows(evidence, root)
    plan = {
        "operation": str(operation),
        "fields": token_fields(body, operation),
        "fields_hash": fields_hash(body),
        "targets": targets,
        "revisions": revisions,
        "diff": _diff_summary(evidence),
        "package_hash": str(evidence.get("package_hash") or ""),
    }
    plan["plan_hash"] = digest(plan)
    return plan


def _secret(gate) -> bytes:
    return csrf_mod.secret(gate).encode("utf-8")


def issue(gate, plan: dict, *, ttl_s: int = DEFAULT_TTL_S, now: float | None = None) -> str:
    """Sign ``plan`` with issued/expired times; returns one URL-safe token."""
    moment = int(time.time() if now is None else now)
    payload = {
        "v": PLAN_VERSION,
        "operation": plan["operation"],
        "fields_hash": plan["fields_hash"],
        "plan_hash": plan["plan_hash"],
        "issued_at": moment,
        "expires_at": moment + int(ttl_s),
        "plan": plan,
    }
    raw = canonical(payload)
    mac = hmac.new(_secret(gate), raw, hashlib.sha256).hexdigest()
    body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{body}.{mac}"


def verify(gate, token, *, now: float | None = None) -> tuple[dict, str]:
    """``(payload, "")`` or ``({}, reason)``; signature then server time."""
    text = str(token or "").strip()
    if "." not in text:
        return {}, "plan_token 缺失或格式不对：请重新预览"
    body, _, mac = text.rpartition(".")
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        expected = hmac.new(_secret(gate), raw, hashlib.sha256).hexdigest()
    except (ValueError, TypeError):
        return {}, "plan_token 无法解码：请重新预览"
    if not hmac.compare_digest(mac, expected):
        return {}, "plan_token 签名不符：请重新预览"
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return {}, "plan_token 内容非法：请重新预览"
    if not isinstance(payload, dict) or payload.get("v") != PLAN_VERSION:
        return {}, "plan_token 版本不支持：请重新预览"
    moment = time.time() if now is None else float(now)
    try:
        expires = float(payload.get("expires_at") or 0)
        issued = float(payload.get("issued_at") or 0)
    except (TypeError, ValueError):
        return {}, "plan_token 时间非法：请重新预览"
    if issued > moment + 60 or expires < moment:
        return {}, "plan_token 已过期：请重新预览"
    return payload, ""


__all__ = ["DEFAULT_TTL_S", "PLAN_VERSION", "build_plan", "canonical", "digest",
           "fields_hash", "issue", "token_fields", "verify"]
