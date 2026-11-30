"""The read-only half of #151: what this deployment is, item by item.

Why this module exists
---------------------
#151 is 23 configuration items and only six of them are writable. The other
seventeen are **displays** whose value is that a person can finally see them:
the numeric thresholds that live in code (T2/T3), the four ports (P1), the four
paths and their derivation (P2), the model table and the models this machine can
actually run (the model and catalog items), the charters (item R2), the
``auth/`` inventory
(item A1), the role
permission matrix (A2), the ledger's shape (G1) and the two existing operations
(E3/E4).

Two rules shape everything here:

* **A read may not become a write.** Every file is opened read-only, and the
  allowlist goes through the pure merge+gate rather than ``allowlist.load`` — the
  same reason :mod:`super_agent.workbench_ui_config` does (#148). The project
  table, the model table and the charter list already have readers; this module
  reuses them instead of adding a second opinion.
* **An unreadable source is reported, never rendered as an empty one.** The
  ledger has a known-undecodable line, a model catalog may be absent, ``auth/``
  may be empty. Each of those gets a sentence in ``problems``; a table with no
  rows and no sentence reads as "nothing configured", which is a different fact.

Nothing here returns a credential **value**. A1 is an inventory: file name, byte
count, whether it is configured.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path

from . import allowlist, config_defaults, workbench_trash
from .workbench_ui_config_roles import permissions

#: The four loopback ports this deployment binds, with the key each comes from.
#: Order is the reading order: the bus first because everything else talks to it.
PORTS = (
    ("wss_bus", "bus.port", 58800, "引擎与派单器之间的本地总线"),
    ("decide_watch", "engine.at_question_port", 58731, "AT 问答页／decide_watch"),
    ("readapi", "readapi.port", 58732, "launcher 只读 API"),
    ("workbench_ui", "workbench_ui.port", 58733, "本工作台页面"),
)

#: The declared paths P2 shows. ``derived`` says whether the value follows the
#: workbench root or is independent — that is the column the issue asks for
#: (「标出哪些随根推导、哪些独立配置」).
PATHS = (
    ("state_dir", "paths.state_dir", True, "会话台账与会话状态"),
    ("engine_state_dir", "paths.engine_state_dir", True, "引擎/AT 产出"),
    ("project_env_dir", "paths.project_env_dir", True, "项目环境说明"),
    ("trash_root", "paths.trash_root", True, "回收站（全局共用）"),
    ("workbench_root", "engine.workbench_root", False, "工作台根本身"),
)


def ports(doc: dict) -> list[dict]:
    """P1: each port's config key, the declared value, the default, and whether
    something is listening on it.

    The probe is a local ``connect_ex`` with a 0.3 s timeout: four ports, no DNS,
    no name resolution. "Someone is listening" is not "**this** deployment is
    listening" — the column is labelled in the page accordingly, because claiming
    ownership from a TCP handshake would be the kind of guess this page exists to
    avoid.
    """
    out = []
    for name, key, default, role in PORTS:
        declared = _get(doc, key)
        value = int(declared) if isinstance(declared, int) else default
        out.append({"name": name, "key": key, "value": value, "default": default,
                    "declared": declared is not None, "role": role,
                    "listening": _listening(value)})
    return out


def paths(doc: dict, root) -> list[dict]:
    """P2: every declared path, its effective value, and whether it follows the root.

    A relative value is shown as the declared text plus the resolved form, because
    "``data``" and "``D:/wb/data``" are the same fact written two ways and an
    operator debugging a path needs to see both.

    ``derived_from_root`` is **measured, not declared** (QA P2-2): a relative
    value follows the root, an absolute one is independent of it, and a row that
    hard-coded ``True`` labelled an absolute ``D:/…/data`` as root-derived. The
    last column of :data:`PATHS` is therefore a *kind* (``follows``), and the
    answer per deployment is computed from the value the document actually holds.
    """
    out = []
    for name, key, follows, role in PATHS:
        raw = _get(doc, key)
        effective = _anchor(raw, root) if raw else ""
        derived = _follows_root(raw, root) if follows else False
        out.append({"name": name, "key": key, "declared": raw or "",
                    "effective": effective, "derived_from_root": derived,
                    "role": role})
    return out


def _follows_root(raw, root) -> bool:
    """Whether the declared value resolves *below* ``root``.

    An absolute value inside the root is still root-derived in effect; one outside
    it is not. An undeclared value answers ``False`` — "not configured" is not a
    derivation, and the page prints the effective empty cell beside it.
    """
    text = str(raw or "").strip()
    if not text:
        return False
    try:
        Path(_anchor(text, root)).resolve().relative_to(Path(root).resolve())
        return True
    except (ValueError, OSError):
        return False


def trash(doc: dict, root) -> dict:
    """P3: the bin's address **and its source**, with the probe's verdict.

    判据 1/2/5 ask for exactly this triple: unconfigured ⇒ ``<root>/trash`` with
    ``source=default``; configured ⇒ the configured path with ``source=config``;
    unreadable ⇒ a problem, not an empty directory.
    """
    path, source = workbench_trash.for_document(doc, root=root)
    return {"path": str(path), "configured": source == workbench_trash.SOURCE_CONFIG,
            "source": source, **workbench_trash.probe(path)}


def models(doc: dict, *, root=None, catalog=None) -> dict:
    """The declared table, and what this machine can actually run.

    ``catalog`` is injectable so the page can be tested without reading the
    operator's ``config.toml``. It is loaded through
    :func:`super_agent.dispatch_cli.load_catalog` — the same reader the dispatcher
    validates a choice against — so the page cannot offer a model the dispatcher
    would refuse.
    """
    from . import pick_worker_model

    declared = str((doc.get("engine") or {}).get("model_profiles_path")
                   or (doc.get("models") or {}).get("profiles_file") or "").strip()
    table: dict = {}
    problem = ""
    path = Path(declared) if declared else None
    if path is not None and not path.is_absolute() and root is not None:
        path = Path(root) / path
    if path is not None and path.is_file():
        try:
            table = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            problem = f"模型画像表读不出：{type(exc).__name__}: {exc}"
    elif path is not None:
        problem = f"模型画像表不存在：{path}"
    profiles = table.get("profiles") if isinstance(table, dict) else {}
    rotation = table.get("rotation") if isinstance(table, dict) else None
    return {
        "profiles_file": str(path) if path else "",
        "problem": problem,
        "rotation": rotation if isinstance(rotation, list) else [],
        "builtin_rotation": list(pick_worker_model.ROTATION),
        "profiles": profiles if isinstance(profiles, dict) else {},
        "available": _available(catalog),
    }


def _available(catalog=None) -> dict:
    """The models the kimi-code config declares, or **why it could not ask**.

    判据 2 of #151 is the #148 rule again: a failed fetch shows the reason and
    never an empty list, because an empty dropdown reads as "you have no models"
    rather than "the catalog could not be read".
    """
    if catalog is None:
        try:
            from . import dispatch_cli

            catalog = dispatch_cli.load_catalog()
        except Exception as exc:                       # noqa: BLE001  reported, not raised
            return {"ok": False, "problem": f"拉取可用模型失败：{type(exc).__name__}: {exc}",
                    "providers": [], "models": []}
    try:
        providers = sorted(str(name) for name in catalog.providers)
        rows = [{"model": alias, "provider": catalog.provider_of(alias),
                 "efforts": catalog.efforts_of(alias),
                 "default_effort": catalog.default_effort_of(alias)}
                for alias in catalog.aliases]
    except (AttributeError, TypeError) as exc:
        return {"ok": False, "problem": f"模型目录形状不对：{type(exc).__name__}: {exc}",
                "providers": [], "models": []}
    if not rows:
        return {"ok": False, "problem": "kimi-code 配置里没有声明任何模型",
                "providers": providers, "models": []}
    return {"ok": True, "problem": "", "providers": providers, "models": rows}


def thresholds(doc: dict) -> dict:
    """T2/T3: the numbers that live in **code**, shown so nobody hunts for a key.

    Read from the modules themselves rather than copied here: a threshold that
    drifted from the code would be the worst kind of documentation. ``editable``
    is false for all of them this milestone — configuring them is its own ticket,
    and a page that implied otherwise would invite hand edits to a gate.
    """
    from . import ctx_gate, decide_watch

    entries = [
        {"group": "ctx_gate", "name": "oneshot_refuse", "value": ctx_gate.THRESHOLD_ONESHOT_REFUSE,
         "note": "一次性 worker 的拒绝线"},
        {"group": "ctx_gate", "name": "refuse", "value": ctx_gate.THRESHOLD_REFUSE,
         "note": "长命角色的拒绝线"},
        {"group": "ctx_gate", "name": "pm_warn", "value": ctx_gate.PM_TIERS["warn"],
         "note": "pm- 系预警线"},
        {"group": "ctx_gate", "name": "pm_refuse", "value": ctx_gate.PM_TIERS["refuse"],
         "note": "pm- 系拒绝线"},
        {"group": "ctx_gate", "name": "handoff", "value": ctx_gate.THRESHOLD_HANDOFF,
         "note": "交接线"},
        {"group": "ctx_gate", "name": "force_hard", "value": ctx_gate.THRESHOLD_FORCE_HARD,
         "note": "硬顶"},
        {"group": "delivery", "name": "max_per_day",
         "value": decide_watch.DELIVERY_MAX_PER_DAY,
         "note": "单张单每日交付提醒上限（熔断）"},
    ]
    for row in entries:
        row["editable"] = False
    return {"rows": entries,
            "note": "阈值写死在代码里：改需改代码并重跑测试；配置化另立单（#151 T2/T3）"}


def charters(doc: dict) -> dict:
    """R2: the charter files, name and path, viewable and **not editable**.

    The list is the directory's, not a constant: a charter added to
    ``rules/charters/`` must appear without a code change, and one removed must
    stop being offered. The directory is this checkout's
    (``<checkout>/rules/charters``) because that is where :mod:`super_agent.charters`
    finds the baseline.
    """
    from . import charters as charter_mod

    base = Path(charter_mod.__file__).resolve().parents[1] / "rules" / "charters"
    rows = []
    if not base.is_dir():
        return {"ok": False, "problem": f"章程目录不存在：{base}", "rows": []}
    for path in sorted(base.glob("*.md")):
        try:
            size = path.stat().st_size
        except OSError as exc:
            rows.append({"name": path.stem, "path": "", "bytes": 0,
                         "problem": f"{type(exc).__name__}: {exc}"})
            continue
        rows.append({"name": path.stem, "path": str(path), "bytes": size,
                     "problem": ""})
    return {"ok": bool(rows), "problem": "" if rows else "章程目录里没有 .md 文件",
            "rows": rows,
            "note": "只读：改章程实体走 rules/_pending.md 提案流程，本页不提供在线编辑"}


def auth(root) -> dict:
    """A1: the credential directory's inventory — names and sizes, never contents."""
    base = Path(root) / "auth"
    if not base.is_dir():
        return {"ok": False, "problem": f"auth/ 不存在：{base}（凭据目录不入库，克隆里没有）",
                "rows": [], "configured": False}
    rows = []
    for path in sorted(base.iterdir()):
        try:
            stat = path.stat()
        except OSError as exc:
            rows.append({"name": path.name, "bytes": 0, "is_dir": path.is_dir(),
                         "problem": f"{type(exc).__name__}: {exc}"})
            continue
        rows.append({"name": path.name, "bytes": stat.st_size,
                     "is_dir": path.is_dir(), "problem": ""})
    configured = any(row["bytes"] > 0 and not row["is_dir"] for row in rows)
    return {"ok": True, "problem": "", "rows": rows, "configured": configured,
            "note": "只看文件名与字节数，不显示内容；本单不做权限修改"}


def ledger(root, doc: dict, *, config_path=None) -> dict:
    """G: the ledger's location and shape, for the export form's defaults."""
    from . import workbench_ledger_io, workbench_ui_config

    path = workbench_ui_config.runtime_file(root, doc, config_path,
                                            workbench_ledger_io.LEDGER_NAME)
    if path is None:
        return {"ok": False, "path": "", "rows": 0, "skipped": 0,
                "problem": f"找不到 {workbench_ledger_io.LEDGER_NAME}"}
    try:
        rows, problems, _blank = workbench_ledger_io.read_rows(path)
    except OSError as exc:
        return {"ok": False, "path": workbench_ui_config.relative_to_root(path, root),
                "rows": 0, "skipped": 0, "problem": str(exc)}
    return {"ok": True,
            "path": workbench_ui_config.relative_to_root(path, root),
            "rows": len(rows), "skipped": len(problems), "problem": "",
            "bytes": path.stat().st_size}


def operations(root) -> dict:
    """E3/E4 plus the four import/export entry points: what a person can run.

    E3 is :func:`super_agent.workbench_backup.backup_create` and E4 is
    ``migration_preview`` → ``migration_apply``. Both already exist and both keep
    their own preview discipline, so the page offers them as **calls**, not as
    re-implementations: a second backup writer would be a second answer to what a
    package is.
    """
    return {"rows": [
        {"name": "backup_create", "kind": "backup",
         "note": "调 backup_create(root, mode=auto)；不自动清理旧备份"},
        {"name": "migration_preview", "kind": "migration",
         "note": "先 preview：显示目标非空、冲突清单、旧绝对路径残留"},
        {"name": "migration_apply", "kind": "migration",
         "note": "确认后 apply：预导入备份 → 暂存 → 对账 → 原子切换 → 失败恢复"},
        {"name": "ledger_export", "kind": "io", "note": "按项目／时间导出 JSONL，报告坏行"},
        {"name": "ledger_import", "kind": "io", "note": "只追加匹配行，原有行数不减"},
        {"name": "config_export", "kind": "io", "note": "导出脱敏副本，token 0 命中"},
        {"name": "config_import", "kind": "io", "note": "逐字段 diff；拒绝 auth/；写前备份"},
    ], "root": str(root)}


def _listening(port: int) -> bool:
    """Whether something accepts a connection on ``127.0.0.1:port`` right now."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _get(doc: dict, dotted: str):
    node: object = doc
    for part in dotted.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _anchor(raw, root) -> str:
    """A declared path as it resolves: absolute stays, relative joins ``root``."""
    text = str(raw or "").strip()
    if not text:
        return ""
    path = Path(text)
    if path.is_absolute():
        return str(path)
    return str((Path(root) / path).resolve())


#: The default table, re-exported so a page can show "declared vs default" for a
#: key the document does not name (P1 needs the default per port).
DEFAULTS = config_defaults.DEFAULTS

#: The gate, re-exported so a caller validating an imported table does not have to
#: import the loader: one name, one rule (#151 C2).
validate = allowlist.validate


__all__ = ["DEFAULTS", "PATHS", "PORTS", "auth", "charters", "ledger", "models",
           "operations", "paths", "permissions", "ports", "thresholds", "trash",
           "validate"]
