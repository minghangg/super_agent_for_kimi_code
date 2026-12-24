"""Worker startup and effective-config postcheck helpers (V4 §7.4)."""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import (
    deployment_preview,
    launcher_stop,
    migration_job_store as store_mod,
    migration_start,
    platform_parts,
    workbench_engine_config as engine_mod,
    workbench_runtime_paths as runtime_paths,
)
from .migration_worker_io import _spec_runtime
from .workbench_result import result


def _page_base(url: str) -> str:
    parts = str(url or "").strip().split("?", 1)[0]
    return parts


def _git_commit() -> str:
    repo = Path(__file__).resolve().parents[1]
    try:
        proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                              cwd=str(repo), capture_output=True, text=True,
                              timeout=5, check=False)
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _page_reachable(url: str, timeout: float = 6.0) -> tuple[bool, int]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            response.read(2048)
            return 200 <= response.status < 400, int(response.status)
    except urllib.error.HTTPError as exc:
        return False, int(exc.code)
    except (OSError, ValueError):
        return False, 0


def _effective_check(target: Path, runtime: Path, spec: dict, health: dict):
    """Effective config vs URL/health; returns ``(ok, findings, details)``."""
    from . import config as config_mod
    from . import listener_config

    findings = []
    details = {}
    paths = {"engine": None}
    argv = list(spec.get("argv") or [])
    if "--config" in argv:
        paths["engine"] = argv[argv.index("--config") + 1]
    engine_path = Path(paths["engine"] or (Path(target) / "engine.json"))
    engine_doc, problem = engine_mod.read_document(engine_path)
    if problem:
        findings.append(f"恢复后 engine 配置读不出：{type(problem).__name__}")
    try:
        config_mod.validate(config_mod._deep_merge(config_mod.DEFAULTS, engine_doc))
    except config_mod.ConfigError as exc:
        findings.append(f"恢复后 engine 配置未通过校验：{exc}")
    effective = listener_config.rows(engine_doc, probe=lambda _port: False)
    details["ports"] = [{key: row.get(key) for key in (
        "name", "key", "value", "enabled", "host")} for row in effective]
    url_file = runtime / "workbench_ui.url"
    on = listener_config.enabled(
        (engine_doc.get("workbench_ui") or {}).get("enabled")
        if isinstance(engine_doc.get("workbench_ui"), dict) else None)
    details["workbench_ui_enabled"] = on
    port_ok = True
    if on:
        if not url_file.is_file():
            findings.append("workbench_ui.url 不存在")
        else:
            url = url_file.read_text(encoding="utf-8").strip()
            try:
                url_port = int(url.split("//", 1)[1].split("/", 1)[0].rsplit(":", 1)[1])
            except (IndexError, ValueError):
                url_port = None
            want = (engine_doc.get("workbench_ui") or {}).get("port")
            if url_port is None or (want is not None and int(want) != url_port):
                findings.append("workbench_ui.url 端口与有效 engine 配置不一致")
            ok, status = _page_reachable(url)
            details["page_status"] = status
            if not ok:
                findings.append(f"目标页面不可访问（HTTP {status}）")
            details["page_base"] = _page_base(url)
    commit = str(health.get("code_commit") or "")
    expected = _git_commit()
    details["code_commit"] = commit
    details["expected_code_commit"] = expected
    if not commit:
        findings.append("health.code_commit 为空")
    elif expected and commit != expected:
        findings.append(f"health.code_commit={commit} 与当前代码 {expected} 不一致")
    details["display_tz"] = (engine_doc.get("display_tz")
                             or config_mod.DEFAULTS.get("display_tz"))
    details["github_source"] = (engine_doc.get("github") or {}).get("source")
    return not findings, findings, details


def _start_and_wait(target: Path, package: Path, request: dict, *,
                    timeout_s: float = 25.0, hooks=None) -> dict:
    target = Path(target)
    built = deployment_preview.restore_plan(
        package, target, remaps=request.get("remaps") or {},
        session_root=request.get("session_root") or "")
    docs = built.get("documents") or {}
    start_docs = {"config/agent.json": docs.get("config/agent.json") or {},
                  "engine.json": (docs.get("engine.json")
                                  or docs.get("external/engine.json") or {})}
    spec = migration_start.start_spec(
        target, start_docs, paths=built.get("path_targets") or {},
        runtime_root=(built.get("path_targets") or {}).get("runtime_root"))
    env = migration_start.clean_env()
    env.update(spec.get("env") or {})
    runtime = _spec_runtime(spec)
    health_path = runtime / "health.json"
    repo = str(Path(__file__).resolve().parents[1])
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "close_fds": True, "env": env,
              "cwd": repo}
    from . import platform_parts
    kwargs.update(platform_parts.subproc.graceful_kwargs())
    try:
        proc = subprocess.Popen(spec["argv"], **kwargs)  # noqa: S603
    except OSError as exc:
        return result("migration_start", ok=False, code="start_failed",
                      errors=[f"目标启动失败：{type(exc).__name__}"],
                      evidence={"start_spec": spec, "runtime_root": str(runtime)})
    deadline = time.monotonic() + float(timeout_s)
    health = {}
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return result("migration_start", ok=False, code="start_failed",
                          evidence={"start_spec": spec, "exit_code": proc.returncode,
                                    "runtime_root": str(runtime)},
                          errors=[f"目标进程启动后退出（rc={proc.returncode}）"])
        snap = store_mod._read_json(health_path) or {}
        if snap.get("running") is True:
            health = snap
            break
        time.sleep(0.25)
    if not health:
        _stop_target(runtime)
        return result("migration_start", ok=False, code="health_timeout",
                      evidence={"start_spec": spec, "runtime_root": str(runtime)},
                      errors=["目标进程未在时限内报告 health.running=true"])
    ok, findings, details = _effective_check(target, runtime, spec, health)
    if not ok:
        _stop_target(runtime)
        return result("migration_start", ok=False, code="postcheck_failed",
                      evidence={"start_spec": spec, "runtime_root": str(runtime),
                                "effective": details},
                      errors=findings)
    page_url = details.get("page_base", "")
    return result("migration_start",
                  evidence={"pid": proc.pid, "start_spec": spec,
                            "runtime_root": str(runtime),
                            "health": {key: health.get(key) for key in (
                                "running", "phase", "code_commit", "degraded",
                                "last_loop_at")},
                            "effective": details, "page_url": page_url,
                            "postcheck": {"ok": True, "findings": [],
                                          "effective": details}})


def _stop_target(runtime: Path) -> dict:
    if not (Path(runtime) / "engine.pid").is_file():
        return {"ok": True, "stopped": False}
    out = launcher_stop.stop(Path(runtime), wait_s=15)
    return {"ok": bool(out.get("ok")), "status": out.get("status"),
            "reason": str(out.get("reason") or "")[:200]}


__all__ = ["_effective_check", "_git_commit", "_page_base", "_page_reachable", "_start_and_wait", "_stop_target"]
