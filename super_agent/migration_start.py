"""Real start specifications for a restored target (V4 §7.4).

The old restore printed ``super_agent --root <dest> run``: no such console
script exists and the launcher has no ``--root``.  One pure function builds the
argv/env pair that both the CLI (for display) and the migration worker (for a
direct ``shell=False`` spawn) use, so the two can never drift.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

DEFAULT_ENGINE_NAME = "engine.json"


def env_path_keys() -> tuple[str, ...]:
    """Every inherited path override the worker must drop before starting target."""
    from . import agent_config_keys, role_config

    keys = list(agent_config_keys.ENV.values())
    if role_config.ROLES_ENV not in keys:
        keys.append(role_config.ROLES_ENV)
    return tuple(keys)


def clean_env(base: dict | None = None) -> dict:
    """Inherited environment without source-deployment path overrides."""
    out = dict(os.environ if base is None else base)
    for key in env_path_keys():
        out.pop(key, None)
    return out


def _anchor(raw, target) -> Path:
    path = Path(os.path.expanduser(str(raw)))
    return (path if path.is_absolute() else Path(target) / path).resolve()


def _doc(documents: dict | None, *names) -> dict:
    docs = documents if isinstance(documents, dict) else {}
    for name in names:
        value = docs.get(name)
        if isinstance(value, dict):
            return value
    return {}


def _read(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _declared_allowlist(agent: dict, engine: dict, target: Path) -> str:
    for doc in (agent, engine):
        github = doc.get("github") if isinstance(doc.get("github"), dict) else {}
        raw = str(github.get("allowlist_file") or "").strip()
        if raw:
            return str(_anchor(raw, target))
    return str((Path(target) / "allowlist.json").resolve())


def _display_argv(argv, platform: str) -> str:
    if platform == "nt":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def _display_env(env: dict, platform: str) -> str:
    parts = []
    for key in sorted(env):
        value = str(env[key])
        if platform == "nt":
            parts.append(f'set "{key}={value}"')
        else:
            parts.append(f"{key}={shlex.quote(value)}")
    if platform == "nt":
        return " && ".join(parts)
    return " ".join(parts)


def display_command(argv: list[str], env: dict, *, platform: str | None = None) -> str:
    """Human-facing command: correct quoting for the current platform."""
    if platform is not None:
        kind = platform
    else:
        from . import platform_parts

        kind = "nt" if platform_parts.is_windows() else "posix"
    prefix = _display_env(env, kind)
    command = _display_argv(argv, kind)
    return f"{prefix} && {command}" if prefix else command


def start_spec(target, documents: dict | None = None, paths: dict | None = None,
               *, runtime_root=None, python: str | None = None,
               platform: str | None = None) -> dict:
    """``{argv, env, display_command}`` for starting the restored target.

    ``documents`` are the restored documents (``config/agent.json``, ``engine``)
    and ``paths`` are the actual remap/path results from the restore plan
    (``engine``, ``allowlist``, ``roles``, ``runtime_root``).  Relative values
    are anchored at ``target``; the worker's current directory is never used.
    """
    dest = Path(os.path.expanduser(str(target))).resolve()
    paths = dict(paths or {})
    agent = _doc(documents, "config/agent.json", "agent.json", "agent")
    engine = _doc(documents, "engine.json", "engine")
    engine_path = paths.get("engine")
    if not engine_path:
        candidate = dest / DEFAULT_ENGINE_NAME
        engine_path = candidate if candidate.is_file() or not documents else candidate
        if not engine and candidate.is_file():
            engine = _read(candidate)
    engine_path = _anchor(engine_path, dest)
    allowlist = paths.get("allowlist")
    allowlist_path = (_anchor(allowlist, dest) if allowlist
                      else Path(_declared_allowlist(agent, engine, dest)))
    root = runtime_root if runtime_root is not None else paths.get("runtime_root")
    if root:
        runtime = _anchor(root, dest)
    else:
        from . import workbench_runtime_paths as runtime_paths

        runtime = runtime_paths.state_root(dest, agent, engine_doc=engine)
    env = {
        "SAFKC_WORKBENCH": str(dest),
        "SAFKC_AGENT_CONFIG": str(dest / "config" / "agent.json"),
        "SAFKC_ALLOWLIST": str(allowlist_path),
    }
    roles = paths.get("roles")
    if roles:
        env["SAFKC_ROLES_FILE"] = str(_anchor(roles, dest))
    argv = [python or sys.executable, "-m", "super_agent.launcher",
            "--config", str(engine_path), "--state-dir", str(runtime),
            "--allowlist", str(allowlist_path), "run"]
    return {"argv": argv, "env": env,
            "display_command": display_command(argv, env, platform=platform)}


__all__ = ["clean_env", "display_command", "env_path_keys", "start_spec"]
