"""Browser preview/apply with signed plans and maintenance locking (V4 §6.2)."""
from __future__ import annotations

import time

from . import workbench_config_signing as signing
from . import workbench_maintenance as maintenance
from .workbench_result import result

#: In-memory one-shot secrets for preview -> apply (never written or echoed).
_PENDING: dict[str, tuple[float, str]] = {}
_PENDING_TTL_S = signing.DEFAULT_TTL_S


def _remember(plan_hash: str, secret: str) -> None:
    now = time.time()
    for key, (expiry, _secret) in list(_PENDING.items()):
        if expiry < now:
            _PENDING.pop(key, None)
    if len(_PENDING) >= 32:
        _PENDING.pop(next(iter(_PENDING)), None)
    _PENDING[plan_hash] = (now + _PENDING_TTL_S, secret)


def _recall(plan_hash: str) -> str:
    entry = _PENDING.get(plan_hash)
    if not entry or entry[0] < time.time():
        _PENDING.pop(plan_hash, None)
        return ""
    return entry[1]


def preview_plan(root, doc: dict, operation: str, body: dict, *, gate,
                 engine=None, runtime_root=None) -> dict:
    """Run the normal preview (zero write), then attach a signed plan token."""
    from . import workbench_config_service as service

    bind: dict = {}
    out = service.preview(root, doc, operation, body, engine=engine,
                          runtime_root=runtime_root, _bind=bind)
    if not out.get("ok"):
        return out
    evidence = bind.get("evidence") or {}
    plan = signing.build_plan(operation, body, evidence, root)
    token = signing.issue(gate, plan)
    if operation == "project_credential_set" and isinstance(body.get("token"), str):
        _remember(plan["plan_hash"], body["token"])
    out["plan_token"] = token
    out["plan_hash"] = plan["plan_hash"]
    out["plan"] = plan
    return out


def _stale(reason: str, evidence=None) -> dict:
    return result("config_apply", ok=False, code="plan_stale",
                  evidence=dict(evidence or {}),
                  errors=[f"plan_stale: {reason}；请重新预览"])


def apply_plan(root, doc: dict, operation: str, body: dict, token: str, *,
               gate, engine=None, runtime_root=None) -> dict:
    """Verify token + recompute plan under the lock, then execute the write."""
    from . import workbench_config_service as service
    from . import workbench_engine_config as engine_mod

    ctx = engine_mod.context(root, engine)
    try:
        with maintenance.acquire_config_lock(
                root, doc, engine_ctx=ctx, runtime_root=runtime_root,
                purpose=operation, allow_reentrant=True):
            payload, problem = signing.verify(gate, token)
            if problem or not payload:
                return _stale(problem or "token 无效")
            if str(payload.get("operation") or "") != str(operation):
                return _stale("operation 与预览时不一致")
            if operation == "project_credential_set" and not body.get("token"):
                secret = _recall(str(payload.get("plan_hash") or ""))
                if secret:
                    body = {**body, "token": secret}
            bind: dict = {}
            fresh = service.preview(root, doc, operation, body, engine=ctx,
                                    runtime_root=runtime_root, _bind=bind,
                                    _skip_lock=True)
            if not fresh.get("ok"):
                if fresh.get("code") in ("invalid_member", "bad_package",
                                         "forbidden_member", "unresolved_binding"):
                    return result("config_apply", ok=False,
                                  code=fresh.get("code") or "plan_stale",
                                  evidence=fresh.get("evidence") or {},
                                  errors=["重新预览失败："]
                                  + list(fresh.get("errors") or []))
                return _stale("重算预览未通过：" + "；".join(
                    fresh.get("errors") or [])[:200],
                    fresh.get("evidence"))
            plan = signing.build_plan(operation, body, bind.get("evidence") or {},
                                      root)
            if plan["plan_hash"] != payload.get("plan_hash") or \
                    plan["fields_hash"] != payload.get("fields_hash"):
                old_plan = payload.get("plan") or {}
                return _stale(_mismatch(old_plan, plan), {"plan_hash": plan["plan_hash"]})
            try:
                return service.apply(root, doc, operation, {**body, "confirm": True},
                                     engine=ctx, runtime_root=runtime_root)
            finally:
                _PENDING.pop(str(payload.get("plan_hash") or ""), None)
    except maintenance.LockBusy as exc:
        return result("config_apply", ok=False, code="maintenance_busy",
                      errors=[str(exc)])


def _mismatch(old: dict, new: dict) -> str:
    if old.get("fields_hash") != new.get("fields_hash"):
        return "字段与预览时不一致"
    if old.get("package_hash") != new.get("package_hash"):
        return "包内容哈希与预览时不一致"
    if old.get("revisions") != new.get("revisions") or \
            old.get("targets") != new.get("targets"):
        return "目标原始 revision 与预览时不一致"
    return "规范化计划与预览时不一致"


def embed_safe(operation: str, body: dict) -> bool:
    """Whether the original body may be placed in hidden form fields."""
    if operation not in ("config_import", "ledger_import", "rules_import"):
        return True
    if body.get("upload_id") or body.get("package_path"):
        return True
    if body.get("include_sensitive") is True:
        return False
    if body.get("auth") or "password_hash" in __import__("json").dumps(
            body, ensure_ascii=False):
        return False
    for key in ("package", "files", "auth", "rules", "text"):
        value = body.get(key)
        if value is None:
            continue
        raw = value if isinstance(value, str) else __import__("json").dumps(
            value, ensure_ascii=False)
        if len(raw) > 8192:
            return False
    total = __import__("json").dumps(body, ensure_ascii=False, default=str)
    return len(total) <= 8192


__all__ = ["apply_plan", "embed_safe", "preview_plan"]
