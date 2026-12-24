"""``ctx_gate_update``: the six ctx-gate thresholds (validated schema only)."""
from __future__ import annotations

import copy

from . import ctx_gate_thresholds as thresholds
from .workbench_config_plan import NEXT_DISPATCH, plan

_CONTROL = frozenset({"confirm", "_phase", "job_id", "plan_hash", "csrf",
                      "confirm_credential_change", "confirm_sensitive_overwrite"})


def ctx_gate_update(root, doc: dict, body: dict) -> dict:
    """Update ``ctx_gate.thresholds.*`` with the same rules the gate enforces."""
    from . import agent_config_validation as validation

    known = set(thresholds.NAMES)
    candidate = copy.deepcopy(doc or {})
    section = candidate.get("ctx_gate")
    if section is None:
        section = {}
        candidate["ctx_gate"] = section
    if not isinstance(section, dict):
        return plan(target="config/agent.json", document=doc, restart=NEXT_DISPATCH,
                    code="invalid_threshold", errors=["ctx_gate 不是对象"])
    table = section.get("thresholds")
    if table is None:
        table = {}
        section["thresholds"] = table
    if not isinstance(table, dict):
        return plan(target="config/agent.json", document=doc, restart=NEXT_DISPATCH,
                    code="invalid_threshold", errors=["ctx_gate.thresholds 不是对象"])
    changed = {}
    for key, value in (body or {}).items():
        if str(key).startswith("_") or key in _CONTROL:
            continue
        name = str(key).split(".")[-1]
        if name not in known:
            return plan(target="config/agent.json", document=doc,
                        restart=NEXT_DISPATCH, code="field_not_allowed",
                        errors=[f"ctx_gate_update 不接受字段 {key!r}；可用："
                                + "、".join(thresholds.NAMES)])
        if value in (None, ""):
            continue
        table[name] = value
        changed[name] = value
    if not changed:
        return plan(target="config/agent.json", document=doc, restart=NEXT_DISPATCH,
                    code="no_change", errors=["没有提供阈值字段"])
    values, problems = thresholds.resolve(candidate)
    if problems:
        return plan(target="config/agent.json", document=doc, restart=NEXT_DISPATCH,
                    code="invalid_threshold", errors=list(problems))
    report = validation.validate(candidate, path="config/agent.json")
    if report.get("errors"):
        return plan(target="config/agent.json", document=doc, restart=NEXT_DISPATCH,
                    code="invalid_threshold", errors=list(report["errors"]))
    return plan(target="config/agent.json", document=candidate,
                restart=NEXT_DISPATCH,
                warnings=["阈值改动按新派单生效；非法或越界值会被整节回退默认"],
                extra={"thresholds": {name: values[name] for name in changed},
                       "effective": values})


__all__ = ["ctx_gate_update"]
