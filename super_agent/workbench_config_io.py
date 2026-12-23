"""Config export and import: the migration package, one conflict rule each (#179).

Merged in from ``workbench_config_paths`` (2026-12-09): the containment rule
(``contained``/``under_auth``/``root_label``) sits here because this module is
what applies it — every incoming package name is a string claiming to be a path,
and the export needs the same three answers for its own labels.

Why this module exists
----------------------
Two operations, one shape, and both fail in ways that cost data.

**Export leaves the deployment, and by ruling it leaves whole.** SR ruling cid
``7385229416`` (user order, 2026-12-04) replaced the earlier 「auth 永不导出」 with
「新机一键可用」: the package carries ``agent.json``, the project table, the model
profiles, the two rule layers, and the **entire ``auth/`` directory** including
token files and ``.env``. The reason is stated in the ruling and worth repeating:
a package a new machine cannot start from is not a migration package, it is a
partial copy that fails at the first dispatch.

What replaces the old refusal is therefore **form, not content**: a banner inside
the package saying it holds credentials, ``0600``/``0700`` permissions on what is
written, and the page still never echo a credential value — 「回显与导出是两回事」.
:data:`SCAN_FINDINGS` keeps ``workbench_backup_plan``'s carrier shapes, but a hit
is now reported as a warning **and named in the banner**, not a refusal: refusing
would contradict the one order that matters here, and silently stripping would
leave a package that looks complete and is not.

**Import arrives from somewhere**, and every name in it is a string claiming to be
a path. :func:`super_agent.workbench_config_io.contained` is the single rule for
that: resolve first, then require the result to stay inside the deployment. It is
what stops ``../escape.json`` and ``x/../auth/github.env`` (QA cid 7385400228
P0-2/P0-3) — a prefix test cannot, because a prefix is not a location.

Nothing here writes. ``apply`` in :mod:`super_agent.workbench_config_service`
owns the transaction; an import is one more plan.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import workbench_backup_plan as plan_mod
from .workbench_result import result

#: Credential **pointer** fields: kept, made portable (see :func:`_redact`). The
#: package carries the real ``auth/`` files, so the pointer must survive the move
#: — a placeholder here is what made a new machine unable to read its own token
#: (SR cid 7386193851 P0-B).
POINTER_FIELDS = ("github.token_file", "github.token_env")

#: Kept as the old name for callers that report "which fields the export touched":
#: same list, different treatment.
DROPPED_FIELDS = POINTER_FIELDS

#: Directory whose **whole content** the package carries (ruling §1). Not a prefix
#: check on incoming names — that is :mod:`super_agent.workbench_config_io`.
AUTH_DIR = "auth"

#: The banner every package carries, printed into ``README.md`` at the package
#: root and repeated in the export's warnings. Tested as text because an operator
#: who opens the package in a file manager sees the file, not the response.
BANNER = (
    "⚠ 本包含明文凭据（auth/ 全目录：token 文件、.env、密钥）。\n"
    "\n"
    "它等同于这台机器的身份：拿到它的人可以代替本部署操作 GitHub。\n"
    "\n"
    "- 只经可信通道传输，落盘位置权限已收紧为 0600／目录 0700；\n"
    "- 用完后立即删除本包（含解压出来的副本）；\n"
    "- 不要提交进任何 git 仓，不要放进共享盘或聊天工具的历史记录。\n"
)

#: What the package's ``README.md`` says besides the banner: the import steps, so a
#: new machine can be brought up from the package alone (ruling §3).
README_BODY = """# 迁移包

本包由配置中心导出，用于把一台机器上的工作台搬到另一台。

## 导入步骤

1. 解压到新机器的工作台根（或先解压到临时目录，再按需移动）。
2. 在配置页执行 `config_import`，把本包的 `files`／`rules` 两段贴入；或在命令行：

   ```bash
   python -m super_agent.workbench_config_service --import <包内 package.json>
   ```

   导入会落 `auth/`（凭据随包到达），写前逐个目录备份，任一失败整批回滚。
3. 核对配置页的「迁移检查单」：本机不存在的路径按新机器实际改。
4. 按 `docs/quickstart.md` 校验：`python -m super_agent.cli doctor` 全绿，再跑一次
   `issue_cli` 调用确认凭据可用。

## 包内结构

| 路径 | 内容 |
|---|---|
| `package.json` | 整包正文：`files`（JSON 文档）、`rules`（两层规则）、`auth`（base64 文件） |
| 本文件 | 警告与导入步骤 |

`auth/` 以 base64 存放在 `package.json` 里，不是解压即用的明文目录：导入之前
它还需要一次确认（`confirm: true`），这样「解压」本身不会把凭据铺到磁盘上。
"""

#: 判据 7's check, reused rather than re-expressed. A hit is a **finding**, not a
#: refusal — see the module docstring.
scan_text = plan_mod.scan_text


def export_paths(root, doc: dict) -> list[tuple[str, Path]]:
    """``(label, path)`` for every JSON document an export carries.

    The project table is resolved through ``github.allowlist_file`` — the same rule
    the D-group write uses (:func:`super_agent.workbench_config_projects.allowlist_path`)
    — because an export that reads ``<root>/allowlist.json`` while the write edits
    the declared file exports a different table than the one being changed (QA
    P1-3). Labels are root-relative when the file is inside the root and the file
    name alone when it is not: an export must not carry a deployment's absolute
    path.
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
    from . import workbench_engine_config as engine_mod

    return engine_mod.append_export_paths(out, root)


def _model_profiles_path(root, doc: dict):
    """The declared model-profile table, or ``None`` when the document names none.

    The key has two spellings (``engine.model_profiles_path`` and
    ``models.profiles_file``) and the write side already reads both in that order
    (:func:`super_agent.workbench_config_ops.model_update`), so the order is copied
    rather than re-decided — two resolutions of one key is how an export and a
    save disagree about which table is in force.
    """
    declared = str((doc.get("engine") or {}).get("model_profiles_path")
                   or (doc.get("models") or {}).get("profiles_file") or "").strip()
    if not declared:
        return None
    path = Path(os.path.expanduser(declared))
    return path if path.is_absolute() else Path(root) / path


def export(root, doc: dict | None = None) -> dict:
    """The migration package: JSON documents, the two rule layers, and ``auth/``.

    Returns ``{"files": ..., "rules": ..., "auth": ..., "readme": ...}`` rendered as
    ``text``. Credential-shaped hits are **findings** carried in
    ``evidence.findings`` and named in the banner; they do not refuse the package.
    """
    base = Path(root)
    document = doc or {}
    files: dict = {}
    warnings: list[str] = []
    findings: list[dict] = []
    for rel, path in export_paths(base, document):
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
        rule = scan_text(json.dumps(data, ensure_ascii=False))
        if rule:
            findings.append({"file": rel, "rule": rule})
        files[rel] = _redact(data)
    rules_text, rules_warnings = _rules_section(base, document)
    warnings.extend(rules_warnings)
    for layer, entries in (rules_text or {}).items():
        for name, text in entries.items():
            rule = scan_text(text)
            if rule:
                findings.append({"file": f"rules/{layer}/{name}", "rule": rule})
    auth_files, auth_warnings = auth_payload(base)
    warnings.extend(auth_warnings)
    if auth_files:
        warnings.append(BANNER.splitlines()[0] + " 包内 auth 文件 "
                        f"{len(auth_files)} 个；用完请删除本包")
    elif not Path(base / AUTH_DIR).is_dir():
        warnings.append(f"{AUTH_DIR}/ 不存在：本包没有凭据，新机需手工补齐后才能派单")
    payload = {"schema_version": 2, "files": files, "auth": auth_files,
               "readme": BANNER + "\n" + README_BODY}
    if rules_text:
        payload["rules"] = rules_text
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    from . import workbench_engine_config as engine_mod

    return result("config_export", evidence={
        "files": files, "bytes": len(text.encode("utf-8")),
        "dropped": list(DROPPED_FIELDS), "count": len(files),
        "rule_files": (sum(len(v) for v in (rules_text or {}).values())),
        "layers": sorted(rules_text or {}),
        "auth_files": len(auth_files),
        "findings": findings,
        "contains_credentials": bool(auth_files),
        **engine_mod.export_evidence(base),
    }, warnings=warnings) | {"text": text}


def auth_payload(root) -> tuple[dict, list[str]]:
    """Every file under ``auth/`` as ``{rel: base64}``, plus what was skipped.

    Base64 because the payload is JSON: a token file is text but a key file need
    not be, and re-encoding through text would corrupt the one thing a new machine
    cannot regenerate. The ``rel`` keeps the ``auth/`` prefix so the import side
    can prove the destination with the **same** containment rule as any other name.

    A file that cannot be read is reported, never dropped quietly: a package that
    silently lacks one credential starts on the new machine and fails at the first
    dispatch, which is the failure this ruling exists to prevent.
    """
    import base64

    base = Path(root) / AUTH_DIR
    out: dict = {}
    warnings: list[str] = []
    if not base.is_dir():
        return out, warnings
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        rel = root_label(root, path)
        try:
            out[rel] = base64.b64encode(path.read_bytes()).decode("ascii")
        except OSError as exc:
            warnings.append(f"{rel} 读不出，未进包：{type(exc).__name__}: {exc}")
    return out, warnings


def _rules_section(root, doc: dict) -> tuple[dict, list[str]]:
    """``{layer: {name: text}}`` for the export's ``rules`` section and its warnings."""
    from . import workbench_config_charter as charter_ops

    section, warnings = charter_ops.rules_export(root, doc)
    section = {layer: files for layer, files in section.items() if files}
    if not section:
        warnings.append("没有可导出的规则层：charter.repo_root 与 charter.project_root "
                        "都未配置或目录为空")
    return section, warnings


def _redact(doc: dict) -> dict:
    """The document with its credential **pointers** kept and only absolute paths cut.

    SR ruling cid ``7386193851`` P0-B: replacing ``github.token_file`` with a
    placeholder shipped a package whose ``auth/`` was present and whose config
    pointed at a Chinese sentence — ``issue_transport.token()`` opened it as a path
    and raised ``TokenMissing``. 「一键恢复」 broke exactly there, while the ruling
    (§2) had already decided that the package carries plaintext credentials and
    only the **page** must not echo them.

    So the value stays, in the one form that survives a change of machine: a path
    **relative to the workbench root** (``auth/github.env``). An absolute value
    from the source machine is cut down to its ``auth/…`` tail when it has one —
    that tail is the same file on the new machine — and otherwise replaced by a
    named placeholder, because an absolute directory from another machine is not a
    credential, it is a wrong pointer.
    """
    out = json.loads(json.dumps(doc))
    for dotted in POINTER_FIELDS:
        section, _, leaf = dotted.partition(".")
        node = out.get(section)
        if not isinstance(node, dict) or leaf not in node:
            continue
        value = str(node[leaf] or "").strip()
        if not value:
            continue
        node[leaf] = _portable_pointer(value) or f"（导出未保留：{leaf} 是另一台机器的绝对路径）"
    return out


def _portable_pointer(value: str) -> str:
    """``auth/…`` relative to the workbench root, or ``""`` when it cannot be one."""
    text = value.replace("\\", "/")
    parts = [part for part in text.split("/") if part]
    if AUTH_DIR in parts:
        return "/".join(parts[parts.index(AUTH_DIR):])
    path = Path(text)
    return "" if path.is_absolute() else text


def prepare_import(root, body: dict) -> dict:
    """Validate an incoming package: every name contained, then diff the JSON files.

    Two checks, in this order, because the second one reads files:

    1. **containment** — :func:`super_agent.workbench_config_io.contained`, so a
       name that resolves outside the deployment (``../x``, an absolute path) or
       into ``auth/`` is refused with the reason. ``auth`` is a legitimate
       destination *for this package* (ruling §1/§3), so it is **not** refused — the
       distinction the old prefix check erased in both directions.
    2. **shape** — a JSON document must be an object; the diff needs that.
    """
    files = body.get("files") or {}
    auth = body.get("auth") or {}
    if not isinstance(files, dict):
        return result("config_import", ok=False, code="files_required",
                      errors=["导入需要 files 对象：{相对路径: 文档}"])
    if not files and not auth and not body.get("rules"):
        # A package may carry only rules or only credentials: 「导入配置包」 is the
        # whole package, and refusing one that has no JSON document would refuse
        # the case the ruling cares most about (a new machine's layer files).
        return result("config_import", ok=False, code="files_required",
                      errors=[("导入需要 files、auth 或 rules 之一："
                               "{相对路径: 文档／凭据} ＋ rules 两层")])
    if not isinstance(auth, dict):
        return result("config_import", ok=False, code="bad_auth",
                      errors=["auth 应是对象：{相对路径: base64 或正文}"])
    rows = []
    for name in sorted(auth):
        target, problem = contained(root, str(name))
        if problem:
            return result("config_import", ok=False, code="bad_path",
                          evidence={"file": str(name)},
                          errors=[f"不接受 {name}：{problem}"])
        if not under_auth(target):
            return result("config_import", ok=False, code="bad_auth",
                          evidence={"file": str(name)},
                          errors=[(f"auth 段只能放 auth/ 下的文件：{name} 解析到 "
                                   f"{root_label(root, target)}")])
    for name in sorted(files):
        text = str(name)
        target, problem = contained(root, text)
        if problem:
            return result("config_import", ok=False, code="bad_path",
                          evidence={"file": text},
                          errors=[f"不接受 {text}：{problem}"])
        if under_auth(target):
            # A credential file is **bytes**, carried base64 (or pasted by hand as
            # text). The object rule below is about JSON documents, and applying it
            # here made every package fail with ``bad_file`` (QA P0-5's own repro).
            continue
        if not isinstance(files[name], dict):
            return result("config_import", ok=False, code="bad_file",
                          evidence={"file": text},
                          errors=[f"{text} 应是 JSON 对象"])
        try:
            current = (json.loads(target.read_text(encoding="utf-8"))
                       if target.is_file() else {})
        except (OSError, ValueError) as exc:
            return result("config_import", ok=False, code="unreadable",
                          evidence={"file": text},
                          errors=[f"{text} 读不出，无法比较：{type(exc).__name__}: {exc}"])
        rows.append({"file": text, "conflicts": conflicts(current, files[name]),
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


def merge(current: dict, incoming: dict) -> dict:
    """The document after an import: incoming keys win, absent keys stay."""
    merged = json.loads(json.dumps(current))
    for key, value in (incoming or {}).items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = merge(merged[key], value)
        else:
            merged[key] = value
    return merged


#: The credential directory's name. A **segment** of a resolved path, which is why
#: it is checked after resolution: ``x/../auth`` is the same directory as ``auth``.
AUTH_SEGMENT = "auth"

#: Longest relative name a package may carry. A guard against a path built from a
#: runaway string, not a policy about how deep a workbench may nest.
MAX_REL_LEN = 512


def contained(root, rel: str) -> tuple[Path | None, str]:
    """``(path, "")`` when ``rel`` lands inside ``root``; ``(None, reason)`` when not.

    ``resolve()`` is what makes this a rule rather than a string test: it collapses
    ``..``, follows a symlink, and answers the question the caller actually has
    ("which file will be written") instead of the one the text suggests.
    """
    text = str(rel or "")
    if not text.strip():
        return None, "文件名为空"
    if len(text) > MAX_REL_LEN:
        return None, f"路径过长（{len(text)} 字符，上限 {MAX_REL_LEN}）"
    base = Path(root).resolve()
    try:
        candidate = (base / text).resolve()
    except (OSError, ValueError) as exc:
        return None, f"{text!r} 解析失败：{type(exc).__name__}: {exc}"
    try:
        candidate.relative_to(base)
    except ValueError:
        return None, (f"{text!r} 解析后落在工作台根之外（{candidate}）："
                      "导入只写本部署之内")
    return candidate, ""


def under_auth(path) -> bool:
    """Whether a **resolved** path sits in an ``auth/`` directory.

    Checked on every segment, not just the first: ``data/auth/x`` is the same
    hazard as ``auth/x``, and that is the rule the backup's exclusion already
    carries (``workbench_backup_plan.is_excluded``).
    """
    return AUTH_SEGMENT in Path(path).parts


def root_label(root, path) -> str:
    """``path`` relative to ``root`` as ``/``-joined text; unchanged when outside.

    A response never carries a deployment's absolute path, and every package
    label is built here so that rule is spelled once.
    """
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return str(path)



__all__ = ["AUTH_DIR", "AUTH_SEGMENT", "BANNER", "DROPPED_FIELDS",
           "MAX_REL_LEN", "POINTER_FIELDS", "README_BODY", "auth_payload",
           "conflicts", "contained", "export", "export_paths", "merge",
           "prepare_import", "root_label", "scan_text", "under_auth"]
