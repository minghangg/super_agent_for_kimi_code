"""Config export and import: redacted copies, one conflict rule each (#151 C).

Why this module exists
----------------------
Two operations, one shape, and both fail in ways that cost data:

* **export** leaves the deployment. The one thing it must never carry is a
  credential, and the file that decides is not this module's opinion of what a
  token looks like — :mod:`super_agent.workbench_backup_plan` already owns the
  carrier shapes ("the same rule the backup's verifier asks", 判据 7), so the
  export is refused if the produced text matches one. The *pointer* fields
  (``github.token_file``, ``github.token_env``) are dropped by name as well:
  a path is not a secret, but an exported config naming the deployment's
  credential file is a map to it, and the issue's criterion is about the file's
  **contents** staying out, which a path plus no contents satisfies only if the
  path is not shipped either.
* **import** arrives from somewhere. ``auth/`` is refused by prefix before the
  body is read (边界「不接受导入 auth/」), and every field is shown as a diff
  before anything is written (C2). A conflict is a key whose current value
  differs from the incoming one — it is reported, never merged silently.

Nothing here writes. ``apply`` in :mod:`super_agent.workbench_config_service`
owns the transaction; an import is one more plan.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import workbench_backup_plan as plan_mod
from .workbench_result import result

#: Files an export carries, relative to the root. Both are read through the same
#: document path so an export cannot disagree with the loader about which file is
#: the deployment's.
EXPORT_FILES = ("config/agent.json", "allowlist.json")

#: Field paths dropped from an export by name. ``paths`` values are kept: they
#: are the deployment's directories, already root-relative on the page, and an
#: export without them cannot be diffed against another deployment.
DROPPED_FIELDS = ("github.token_file", "github.token_env")

#: What may never arrive through an import. A prefix, not an exact name: the
#: boundary is about the directory, and every file under it is a credential.
REFUSED_PREFIXES = ("auth/", "auth\\")

#: The one file the package carries **about** ``auth/``. 边界「auth 密文永不导出」
#: is not satisfied by omitting the directory silently: a fresh machine would
#: read a package with no credentials and no instructions. This note is the
#: structure, never a value, and it is refused on import like everything else
#: under ``auth/`` — a note that could be overwritten by an arbitrary package is
#: a place to put a path the operator would then trust.
AUTH_NOTE_NAME = "auth/README.md"

AUTH_NOTE_TEXT = """# auth/ 不在导出包里

导出只带**结构说明**，不带任何凭据内容（本仓红线：密钥不落盘、不回显、不进导出包）。

新机器上手工补齐：

1. 在工作台根下建 `auth/` 目录（它不入库，克隆里没有）。
2. 按 `docs/auth.md` 的口径放入**指针**，不放入值：
   - GitHub：`auth/<角色>/github.env`，内容只写来源（令牌文件路径或环境变量名）。
   - 其他凭据同理：配置文件里只留来源，值由运行环境提供。
3. 导入完成后打开配置页的「凭据目录」一节，确认已识别；`auth/` 内容永不回显。

导入**拒绝** `auth/` 下的任何文件（含本说明），凭据不经这条路径进出。
"""

#: 判据 7's check, reused rather than re-expressed.
scan_text = plan_mod.scan_text


def export_paths(root, doc: dict) -> list[tuple[str, Path]]:
    """``(label, path)`` for every file an export carries.

    The project table is resolved through ``github.allowlist_file`` — the same
    rule the D-group write uses (:func:`super_agent.workbench_config_projects.allowlist_path`)
    — because an export that reads ``<root>/allowlist.json`` while the write edits
    the declared file exports a different table than the one being changed (QA
    P1-3). The label is root-relative when the file is inside the root and the
    file name alone when it is not: an export must not carry a deployment's
    absolute path.
    """
    from . import workbench_config_projects as projects

    table = projects.allowlist_path(root, doc)
    label = projects.rel(root, table)
    if not label or Path(label).is_absolute():
        label = table.name
    out = [("config/agent.json", Path(root) / "config" / "agent.json"),
           (label, table)]
    profiles = _model_profiles_path(root, doc)
    if profiles is not None:
        plabel = projects.rel(root, profiles)
        if not plabel or Path(plabel).is_absolute():
            plabel = profiles.name
        out.append((plabel, profiles))
    return out


def _model_profiles_path(root, doc: dict):
    """The declared model-profile table, or ``None`` when the document names none.

    #179 第 2 项 promises ``model_profiles`` in the package, and until this line
    the export carried two JSON files and no table. The key has two spellings
    (``engine.model_profiles_path`` and ``models.profiles_file``) and the write
    side already reads both in that order
    (:func:`super_agent.workbench_config_ops.model_update`), so the order is
    copied rather than re-decided — two resolutions of one key is how an export
    and a save disagree about which table is in force.
    """
    declared = str((doc.get("engine") or {}).get("model_profiles_path")
                   or (doc.get("models") or {}).get("profiles_file") or "").strip()
    if not declared:
        return None
    path = Path(os.path.expanduser(declared))
    return path if path.is_absolute() else Path(root) / path


def export(root, doc: dict | None = None) -> dict:
    """``{"files": {rel: document}}`` — redacted, scanned, or a refusal."""
    base = Path(root)
    files: dict = {}
    warnings: list[str] = []
    for rel, path in export_paths(base, doc or {}):
        if not path.is_file():
            warnings.append(f"{rel} 不存在，导出里没有它")
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            return result("config_export", ok=False, code="unreadable",
                          evidence={"file": rel},
                          errors=[f"{rel} 读不出：{type(exc).__name__}: {exc}"])
        if not isinstance(data, dict):
            return result("config_export", ok=False, code="bad_shape",
                          evidence={"file": rel},
                          errors=[f"{rel} 顶层不是对象：导出会产生一个读不回去的文件"])
        files[rel] = _redact(data)
    # The redaction replaces the two pointer fields, so a token pasted into
    # either of them is already gone. The scan runs over the **whole** document
    # being exported, before redaction drops anything, because a credential
    # pasted into some other key is a finding about the deployment and must not
    # be exported either.
    for rel, path in export_paths(base, doc or {}):
        rule = scan_text(json.dumps(_read_or_empty(path), ensure_ascii=False))
        if rule:
            return result("config_export", ok=False, code="credential_shape",
                          evidence={"rule": rule, "file": rel},
                          errors=[(f"{rel} 命中凭据形状（{rule}）：未产出文件。"
                                   "请先把该值从配置里移除（配置里应只有来源，没有值）")])
    # 判据 1 of #179: the promise is 「角色规则」, and until this line the export
    # carried two JSON files and no rules at all. The two layers come from the
    # charters module's own resolution, so the package carries what sessions
    # actually read rather than a second opinion about where rules live.
    rules_text, rules_warnings = _rules_section(base, doc or {})
    warnings.extend(rules_warnings)
    payload = {"schema_version": 1, "files": files}
    if rules_text:
        payload["rules"] = rules_text
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    rule = scan_text(text)
    if rule:
        # A refusal rather than a silent strip: a value that looks like a
        # credential in a config file is a finding about the deployment, and
        # removing it quietly would hide the reason this criterion exists. A
        # rule file is text an operator wrote, so it is scanned like any other.
        return result("config_export", ok=False, code="credential_shape",
                      evidence={"rule": rule},
                      errors=[(f"导出内容命中凭据形状（{rule}）：未产出文件。"
                               "请先把该值从配置里移除（配置里应只有来源，没有值）")])
    return result("config_export", evidence={
        "files": files, "bytes": len(text.encode("utf-8")),
        "dropped": list(DROPPED_FIELDS), "count": len(files),
        "rule_files": (sum(len(v) for v in (rules_text or {}).values())),
        "layers": sorted(rules_text or {}),
    }, warnings=warnings) | {"text": text}


def _rules_section(root, doc: dict) -> tuple[dict, list[str]]:
    """``{layer: {name: text}}`` for the export's ``rules`` section and its warnings.

    ``auth/`` is documented here rather than carried: 边界「auth 密文永不导出」
    means the package must **say** what to do by hand, because a fresh machine
    otherwise reads an export that silently lacks the one directory every session
    needs.
    """
    from . import workbench_config_charter as charter_ops

    section, warnings = charter_ops.rules_export(root, doc)
    section = {layer: files for layer, files in section.items() if files}
    if not section:
        warnings.append("没有可导出的规则层：charter.repo_root 与 charter.project_root "
                        "都未配置或目录为空")
    return section, warnings


def _redact(doc: dict) -> dict:
    """The document without the pointer fields, key by key (never a text rewrite)."""
    out = json.loads(json.dumps(doc))
    for dotted in DROPPED_FIELDS:
        section, _, leaf = dotted.partition(".")
        node = out.get(section)
        if isinstance(node, dict) and leaf in node:
            # Replaced with a marker rather than deleted: a reader of the export
            # must be able to tell "this deployment names a credential file" from
            # "this deployment has no such key", and the marker says the first
            # without naming the path.
            node[leaf] = "（已脱敏：导出不含凭据指针）"
    return out


def prepare_import(root, body: dict) -> dict:
    """Validate an incoming export: no ``auth/``, JSON, objects; then diff it.

    The refusal names ``auth/`` explicitly (three surfaces could carry it: a file
    name, a path inside a document, or an entry key), because "not accepted" with
    no reason sends the operator looking for a parser bug.
    """
    files = body.get("files")
    if not isinstance(files, dict) or not files:
        return result("config_import", ok=False, code="files_required",
                      errors=["导入需要 files 对象：{相对路径: 文档}"])
    for name in files:
        text = str(name)
        if any(text.replace("\\", "/").startswith(prefix.replace("\\", "/"))
               for prefix in REFUSED_PREFIXES):
            return result("config_import", ok=False, code="auth_refused",
                          evidence={"file": text},
                          errors=[(f"不接受导入 auth/ 下的任何文件：{text}（边界："
                                   "凭据不经这条路径进出）")])
        if not isinstance(files[name], dict):
            return result("config_import", ok=False, code="bad_file",
                          evidence={"file": text},
                          errors=[f"{text} 应是 JSON 对象"])
    rows = []
    for name in sorted(files):
        path = Path(root) / name
        try:
            current = (json.loads(path.read_text(encoding="utf-8"))
                       if path.is_file() else {})
        except (OSError, ValueError) as exc:
            return result("config_import", ok=False, code="unreadable",
                          evidence={"file": name},
                          errors=[f"{name} 读不出，无法比较：{type(exc).__name__}: {exc}"])
        rows.append({"file": name, "conflicts": conflicts(current, files[name]),
                     "document": files[name]})
    return result("config_import", evidence={"rows": rows,
                                             "conflicts": sum(len(r["conflicts"])
                                                              for r in rows)})


def conflicts(old: dict, new: dict) -> list[dict]:
    """Fields both sides define with different values; incoming-only is not one.

    A conflict is what the operator must decide about. A key the incoming file
    adds is not a conflict — it is an addition the diff already shows — and a key
    only the deployment has is kept, because an import merges rather than replaces
    (the issue asks for「逐字段 diff」, not「整文件替换」).
    """
    from . import workbench_config_diff as diff

    before, after = diff.flatten(old), diff.flatten(new)
    out = []
    for path in sorted(set(before) & set(after)):
        if before[path] != after[path]:
            out.append({"path": path, "current": before[path],
                        "incoming": after[path]})
    return out


def _read_or_empty(path) -> dict:
    """The document before redaction: what the credential scan must look at."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}


def merge(current: dict, incoming: dict) -> dict:
    """The document after an import: incoming keys win, absent keys stay."""
    merged = json.loads(json.dumps(current))
    for key, value in (incoming or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = value
    return merged


__all__ = ["DROPPED_FIELDS", "EXPORT_FILES", "REFUSED_PREFIXES", "conflicts",
           "export", "export_paths", "merge", "prepare_import"]
