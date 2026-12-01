#!/usr/bin/env python
"""Pick a model profile for the next session (user ruling 2026-10-31; ISS-32).

Two jobs, one file, one source of truth (the ``models.profiles_file`` config
value, or the checkout's ``config/model_profiles.json`` when none is set):

* default / ``--json`` / ``--peek`` / ``--log`` -- the worker rotation cursor.
  The candidate list is the ``rotation`` array in the config; the cursor lives
  in ``state/model_rotation.json`` (created on first use).
* ``--profile <role> [--project <name>]`` -- the model/effort for a named role
  (``qa``, ``pm``, ``steward``, ...), read from the ``profiles`` map and, when a
  project is named, from its ``projects.<name>.profiles`` override first (#162).
  There is no ``worker`` key: workers always come from the rotation below (user
  ruling 2026-10-31), so ``--profile worker`` falls back to the built-in default.
  ``--project`` never touches the rotation -- an unknown project is an error,
  not a silent fall back to the global profile.

Every read falls back to the built-in default below when the config is missing
or malformed, so a broken config changes no behaviour -- it only prints a WARN
on stderr. Cooldown (``state/model_cooldown.json``) is unchanged.

Usage:
    python -m super_agent.pick_worker_model                    # -> worker rotation slot
    python -m super_agent.pick_worker_model --peek             # same, without advancing
    python -m super_agent.pick_worker_model --json             # {"model": ..., "effort": ..., "index": N}
    python -m super_agent.pick_worker_model --log wk-<任务>-<日期>
    python -m super_agent.pick_worker_model --profile qa       # -> role profile args
    python -m super_agent.pick_worker_model --profile qa --project lwa
    python -m super_agent.pick_worker_model --profile qa --json
"""
import json
import os
import sys
import time

from . import model_profile_table as table_mod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROFILES = os.path.join(ROOT, "config", "model_profiles.json")


def _state_root() -> str:
    """轮换游标与冷却登记所在的根。

    走 `sess_events.resolve_root()`，与会话事件、台账、`sessions.json` 同一个
    解析链——迁址时游标跟着走，不会「从头开始」让所有 worker 撞到同一档模型。
    解析不出（新检出没配任何根）时才回退本仓 `state/`：轮换游标是运行态，
    不能因为一个没配的部署就抛异常、拒绝派单。
    """
    from . import sess_events, session_events
    try:
        return str(sess_events.resolve_root())
    except session_events.SessionStreamNotConfigured:
        return os.path.join(ROOT, "state")


def _profiles_path() -> str:
    """模型画像表：`models.profiles_file`，未配置则本仓 `config/model_profiles.json`。"""
    from . import agent_config
    return agent_config.model_profiles_file() or PROFILES


def _rotation_file() -> str:
    return os.path.join(_state_root(), "model_rotation.json")


def _rotation_log() -> str:
    return os.path.join(_state_root(), "model_rotation.log")


def _cooldown_file() -> str:
    return os.path.join(_state_root(), "model_cooldown.json")

# 内置默认：config 缺失/坏掉时行为与本单之前逐字一致。
# 用户 2026-11-02 定：worker 只用 cdy dsp v4.1 flash（其它模型太耗积分）。
ROTATION = [
    {"model": "cb-deepseek-v4.1-flash", "effort": "high"},
]
PROVIDER = "codebuddy"
#: The built-in default pair lives in :mod:`model_profile_table` so this module
#: and ``dispatch_adapter`` cannot drift into two answers. Re-exported here
#: because tests and callers already name it through this module.
FALLBACK_PROFILE = table_mod.FALLBACK_PROFILE

# 冷却登记：{"model": "until(YYYY-MM-DDTHH:MM:SS)"}；冷却中的模型自动跳过。
# 来源＝429 报文里的「预计 ... 重置后恢复」，由 supervisor 或 PM 手工登记。
# 具体文件由 `_cooldown_file()` 从 `paths.state_dir` 派生。


def warn(msg: str) -> None:
    table_mod.warn(msg)


def _bad(profile: dict) -> bool:
    return not table_mod.entry_ok(profile)


def load_profiles(path: str = "") -> dict:
    """Return the parsed config, or ``{}`` when it is missing/invalid.

    Validation (ISS-32, extended by #162): ``schema_version`` must be one this
    module understands (1 or 2), ``rotation`` must be a non-empty list of
    ``{model, effort}``, every profile must carry a string ``model`` and
    ``effort``, and -- when present -- the ``projects`` layer must be shaped the
    same way and must not carry its own ``rotation``. Anything else is a bad
    config: keep the built-in defaults and warn -- never raise, never change
    behaviour. A schema 1 table is valid and yields no WARN.
    """
    path = path or _profiles_path()
    if not os.path.isfile(path):
        warn(f"没有模型画像表 {path}，回退内置默认")
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        warn(f"读不到 {path}（{exc}），回退内置默认")
        return {}
    except ValueError as exc:
        warn(f"{path} 不是合法 JSON（{exc}），回退内置默认")
        return {}
    if not isinstance(data, dict):
        warn(f"{path} 顶层不是对象，回退内置默认")
        return {}
    if "schema_version" not in data:
        warn(f"{path} 缺 schema_version，视为坏配置，回退内置默认")
        return {}
    if data.get("schema_version") not in table_mod.SCHEMA_VERSIONS:
        warn(f"{path} 的 schema_version={data.get('schema_version')!r} 不认识"
             f"（支持 {table_mod.SCHEMA_VERSIONS}），回退内置默认")
        return {}
    rotation = data.get("rotation")
    if not isinstance(rotation, list) or not rotation:
        warn(f"{path} 的 rotation 不是非空列表，视为坏配置，回退内置默认")
        return {}
    for i, cand in enumerate(rotation):
        if _bad(cand):
            warn(f"{path} 的 rotation[{i}] 缺 model/effort，视为坏配置，回退内置默认")
            return {}
    profiles = data.get("profiles")
    if not isinstance(profiles, dict):
        warn(f"{path} 的 profiles 不是对象，视为坏配置，回退内置默认")
        return {}
    for name, prof in profiles.items():
        if _bad(prof):
            warn(f"{path} 的 profiles[{name}] 缺 model/effort，视为坏配置，回退内置默认")
            return {}
    problem = table_mod.projects_problem(data.get("projects"))
    if problem:
        warn(f"{path} 的 {problem}，视为坏配置，回退内置默认")
        return {}
    return data


def rotation_of(cfg: dict) -> list:
    return cfg.get("rotation") or ROTATION


def profile_of(cfg: dict, role: str, project: str = "") -> tuple:
    """(profile dict, source) for a role, optionally scoped to one project.

    ``source`` is ``project``/``role``/``fallback`` when a project is named and
    ``config``/``fallback`` when it is not -- the latter is what callers read
    before the project layer existed (#162). An undeclared project raises
    :class:`~super_agent.model_profile_table.UnknownProject`.
    """
    return table_mod.pick(cfg or {}, role, project)


def load_cooldown() -> dict:
    try:
        with open(_cooldown_file(), encoding="utf-8") as fh:
            data = json.load(fh)
        return {k: v for k, v in data.items() if isinstance(v, str)}
    except (OSError, ValueError):
        return {}


def cooling(model: str, cooldown: dict) -> bool:
    until = cooldown.get(model)
    if not until:
        return False
    try:
        return time.strptime(until, "%Y-%m-%dT%H:%M:%S") > time.localtime()
    except ValueError:
        return False


def load_index() -> int:
    try:
        with open(_rotation_file(), encoding="utf-8") as fh:
            return int(json.load(fh).get("index", 0))
    except (OSError, ValueError, TypeError):
        return 0


def save_index(index: int) -> None:
    target = _rotation_file()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    tmp = target + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"index": index, "updated": time.strftime("%Y-%m-%dT%H:%M:%S")}, fh, ensure_ascii=False)
    os.replace(tmp, target)


def _flag(argv: list[str], name: str) -> str:
    """The value after ``name``, or ``""``. ``--flag`` given last is ``""``."""
    if name not in argv:
        return ""
    i = argv.index(name)
    return argv[i + 1] if i + 1 < len(argv) else ""


def main(argv: list[str]) -> int:
    peek = "--peek" in argv
    as_json = "--json" in argv
    role = ""
    if "--profile" in argv:
        role = _flag(argv, "--profile")
        if not role:
            print("--profile 需要一个角色名，例：--profile qa", file=sys.stderr)
            return 2
    project = _flag(argv, "--project")
    note = _flag(argv, "--log")

    cfg = load_profiles()
    rotation = rotation_of(cfg)
    if project:
        try:
            table_mod.check_project(cfg, project)
        except table_mod.UnknownProject as exc:
            print(f"pick_worker_model: {exc}", file=sys.stderr)
            return 2

    if role:
        try:
            prof, source = profile_of(cfg, role, project)
        except table_mod.UnknownProject as exc:
            print(f"pick_worker_model: {exc}", file=sys.stderr)
            return 2
        if note:
            log = _rotation_log()
            os.makedirs(os.path.dirname(log), exist_ok=True)
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')}\t{note}\t{prof['model']}\t{prof['effort']}\n")
        if as_json:
            out = {"model": prof["model"], "effort": prof["effort"],
                   "profile": role, "source": source}
            if project:
                out["project"] = project
            print(json.dumps(out, ensure_ascii=False))
        else:
            print(f"--provider {PROVIDER} --model {prof['model']} --effort {prof['effort']}")
        return 0

    index = load_index() % len(rotation)
    cooldown = load_cooldown()
    skipped = []
    for _ in range(len(rotation)):
        candidate = rotation[index]
        if not cooling(candidate["model"], cooldown):
            break
        skipped.append(candidate["model"])
        index = (index + 1) % len(rotation)
    pick = rotation[index]
    if not peek:
        save_index((index + 1) % len(rotation))
    if skipped:
        print(f"[i] 跳过冷却中模型：{', '.join(skipped)}", file=sys.stderr)
    if note:
        log = _rotation_log()
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')}\t{note}\t{pick['model']}\t{pick['effort']}\n")

    if as_json:
        print(json.dumps({**pick, "index": index}, ensure_ascii=False))
    else:
        print(f"--provider {PROVIDER} --model {pick['model']} --effort {pick['effort']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
