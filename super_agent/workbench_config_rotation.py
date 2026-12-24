"""``model_rotation_update``: the global worker rotation, never project-scoped."""
from __future__ import annotations

import json

from . import model_profile_table as table_mod
from .workbench_config_plan import NEXT_DISPATCH, plan, rel
from .workbench_config_table import profiles_path, read


def _entries(raw) -> tuple[list[dict], str]:
    if isinstance(raw, str):
        items = []
        for number, line in enumerate(raw.splitlines(), start=1):
            text = line.strip()
            if not text:
                continue
            parts = [part.strip() for part in text.replace(",", " ").split()]
            if len(parts) < 2:
                return [], f"rotation 第 {number} 行需要 model 与 effort：{text!r}"
            items.append({"model": parts[0], "effort": parts[1]})
        return items, ""
    if isinstance(raw, list):
        items = []
        for index, item in enumerate(raw):
            if isinstance(item, str):
                parts = [part.strip() for part in item.replace(",", " ").split()]
                if len(parts) < 2:
                    return [], f"rotation[{index}] 需要 model 与 effort"
                items.append({"model": parts[0], "effort": parts[1]})
            elif isinstance(item, dict):
                model = str(item.get("model") or "").strip()
                effort = str(item.get("effort") or "").strip()
                if not model or not effort:
                    return [], f"rotation[{index}] 缺 model/effort"
                items.append({"model": model, "effort": effort})
            else:
                return [], f"rotation[{index}] 应是对象或 model,effort 字符串"
        return items, ""
    return [], "rotation 应是列表或每行 model,effort 的文本"


def model_rotation_update(root, doc: dict, body: dict) -> dict:
    """Replace the global rotation array; project-level rotation stays refused."""
    path = profiles_path(root, doc)
    target = rel(root, path)
    project = str(body.get("project") or "").strip()
    if project:
        return plan(target=target, document={}, restart=NEXT_DISPATCH,
                    code="project_rotation_refused",
                    errors=[(f"不支持项目级 worker rotation（projects.{project}.rotation）："
                             "轮换是全局的，项目级覆盖会破坏跨项目平摊额度的边界；"
                             "请去掉 project 字段后提交全局 rotation")])
    got = read(root, doc)
    if got["exists"] and not got["accepted"]:
        return plan(target=target, document={}, restart=NEXT_DISPATCH,
                    code="table_rejected",
                    errors=[got["problem"], "先修文件，再改轮换"])
    entries, problem = _entries(body.get("rotation"))
    if problem:
        return plan(target=target, document=got["table"], restart=NEXT_DISPATCH,
                    code="invalid_rotation", errors=[problem])
    if not entries:
        return plan(target=target, document=got["table"], restart=NEXT_DISPATCH,
                    code="rotation_required", errors=["rotation 至少需要一档 model/effort"])
    current = json.loads(json.dumps(got["table"] or {}))
    if not current:
        current = {"schema_version": 1, "profiles": {}}
    current["rotation"] = entries
    if "profiles" not in current or not isinstance(current.get("profiles"), dict):
        current["profiles"] = {}
    if "schema_version" not in current:
        current["schema_version"] = 1
    verdict = table_mod.table_problem(current)
    if verdict:
        return plan(target=target, document=got["table"], restart=NEXT_DISPATCH,
                    code="invalid_table",
                    errors=[f"改后画像表仍会被派单器拒收：{verdict}"])
    return plan(target=target, document=current, restart=NEXT_DISPATCH,
                warnings=["轮换只影响 worker；新派单起生效，在飞会话不变",
                          "轮换是全局的：不接受项目级 rotation"],
                extra={"rotation": entries})


__all__ = ["model_rotation_update"]
