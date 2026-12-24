"""Config export and import: the migration package, one conflict rule each (#179).

Merged in from ``workbench_config_paths`` (2026-12-09): the containment rule
(``contained``/``under_auth``/``root_label``) sits here because this module is
what applies it — every incoming package name is a string claiming to be a path,
and the export needs the same three answers for its own labels.

Why this module exists
----------------------
Two operations, one shape, and both fail in ways that cost data. Since the
schema-v3 config package (:mod:`super_agent.workbench_config_package`),
:func:`export` delegates to a package that omits ``auth/`` and
``workbench_ui.password_hash``; sensitive members need an explicit
``include_sensitive=true`` and are confirmed again on import. A sensitive package
may still carry the whole ``auth/`` directory, because a package a new machine
cannot start from is not a migration package — what guards it is form: a banner
inside, ``0600``/``0700`` permissions on the file, and no echo of credential
values.

**Import arrives from somewhere**, and every name in it is a string claiming to be
a path. :func:`contained` stays the single containment rule for legacy-v2 names
and ``auth/`` targets: resolve first, then require the result to stay inside the
deployment. The schema-v3 planner adds the member whitelist, manifest hashes and
merge semantics on top of it (:func:`prepare_import` delegates there).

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

#: Sensitive-package banner (kept here for older callers; schema-v3 export in
#: :mod:`workbench_config_package` carries its own form).
BANNER = (
    "⚠ 本包含明文凭据（auth/）与/或 workbench_ui.password_hash 等敏感配置。\n"
    "它等同于这台机器上相应部分的身份；只经可信通道传输，用完后删除。\n"
)

#: README for the schema-v3 config package; only the real CLI entry is named.
README_BODY = """# 配置包（schema v3）

本包由配置中心导出，只含配置项，不含运行态数据；用 `super_agent.workbench_config_cli`
预览与恢复。普通包不含 `auth/` 与 `workbench_ui.password_hash`（保留其他 UI 字段）；
敏感内容仅在显式 `--include-sensitive` 导出时出现，顶部带「明文凭据」横幅，只经可信
通道传输并在用完后删除。

## 导出

```bash
python -m super_agent.workbench_config_cli export --root <root> --out <package.json>
```

需要凭据或登录密码哈希时追加 `--include-sensitive`。

## 预览（不写文件）

```bash
python -m super_agent.workbench_config_cli preview --root <root> --package <package.json>
```

把 stdout 给出的 `plan_hash` 带入 apply；根外成员必须显式
`--remap <kind>=<目标路径>`（也接受 `--remap <旧路径>=<新路径>`），否则报
`unresolved_binding`。需要显式删除时追加 `--deletions <点路径>`。

## 应用

```bash
python -m super_agent.workbench_config_cli apply --root <root> \\
  --package <package.json> --plan-hash <plan_hash> --confirm
```

缺少 `--confirm` 不会写入；包内容、字段、选项或目标 revision 变化报
`plan_hash_mismatch`，需重新预览。敏感包需 `--include-sensitive`；旧版 v2 需
`--allow-legacy-v2`；覆盖已有密码哈希需 `--confirm-sensitive-overwrite`；凭据指针
变更需 `--confirm-credential-change`；删除哈希需
`--deletions workbench_ui.password_hash --include-sensitive`。

## 恢复后检查

```bash
python -m super_agent.cli inspect --root <root>
python -m super_agent.bootstrap check --root <root>
```

需要重启的项按提示重启引擎后核对 `/config` 与 `/health`。

## 不要与其他格式混用

完整机器迁移请用完整迁移包与 `python -m super_agent.migration`
（`export` / `restore` / `status`），备份用 `python -m super_agent.cli backup`；
本配置包 JSON 不能交给 `migration restore`。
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


def export(root, doc: dict | None = None, *, include_sensitive: bool = False,
           engine=None) -> dict:
    """Schema-v3 config package (delegates to :mod:`workbench_config_package`)."""
    from . import workbench_config_package as package_mod

    return package_mod.export_package(root, doc,
                                      include_sensitive=include_sensitive,
                                      engine=engine)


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
    """Validate member whitelist/containment for a package (strict)."""
    from .workbench_config_package_legacy import prepared_import

    return prepared_import(root, body)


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
