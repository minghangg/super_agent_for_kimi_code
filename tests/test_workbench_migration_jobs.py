"""M4: migration jobs, clean-target CLI/bootstrap paths, real start and rollback."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import pytest
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from page_support import bind_workbench_env

from super_agent import (
    deployment_manifest,
    deployment_plan,
    deployment_preview,
    launcher_stop,
    migration,
    migration_jobs as jobs,
    migration_restore,
    migration_start,
    migration_worker,
    platform_parts,
    workbench_config_service as config_service,
    workbench_maintenance as maintenance,
    workbench_service,
    workbench_ui_config as ui_config,
    workbench_ui_serve as serve,
    workbench_ui_view as view,
)

pytestmark = pytest.mark.xdist_group(name="migration_jobs")

REPO = Path(__file__).resolve().parent.parent
SYNTHETIC_HASH = "pbkdf2$" + "s" * 24
HIDDEN = re.compile(r'<input type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"')


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _write(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def _hidden(html: str) -> dict:
    return {key: value for key, value in HIDDEN.findall(html)}


def _wait_health(runtime: Path, timeout: float = 45.0) -> dict:
    deadline = time.monotonic() + timeout
    health = runtime / "health.json"
    while time.monotonic() < deadline:
        try:
            snap = json.loads(health.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            snap = {}
        if snap.get("running") is True:
            return snap
        time.sleep(0.2)
    return {}


def _wait_url(runtime: Path, timeout: float = 30.0) -> str:
    deadline = time.monotonic() + timeout
    path = runtime / "workbench_ui.url"
    while time.monotonic() < deadline:
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text:
            return text
        time.sleep(0.1)
    return ""


def _git_commit() -> str:
    proc = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=str(REPO),
                          capture_output=True, text=True, timeout=5, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _spawn(spec: dict):
    env = migration_start.clean_env()
    env.update(spec.get("env") or {})
    kwargs = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
              "stderr": subprocess.DEVNULL, "close_fds": True, "env": env,
              "cwd": str(REPO)}
    kwargs.update(platform_parts.subproc.graceful_kwargs())
    return subprocess.Popen(spec["argv"], **kwargs)


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.box = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.restore_env = bind_workbench_env()
        self.addCleanup(self.restore_env)
        self._env_patch = mock.patch.dict(
            os.environ, {"SAFKC_ROLES_FILE": str(self.box / "no-roles.json")})
        self._env_patch.start()
        self.addCleanup(self._env_patch.stop)
        self._roots: list[Path] = []
        self.addCleanup(self._stop_roots)

    def _track(self, root: Path) -> Path:
        self._roots.append(Path(root))
        return Path(root)

    def _stop_roots(self):
        for root in self._roots:
            for runtime in (root / "data", root):
                if (runtime / "engine.pid").is_file():
                    try:
                        launcher_stop.stop(runtime, wait_s=60)
                    except Exception:  # noqa: BLE001  cleanup best effort
                        pass

    def make_source(self, name: str = "src", *, projects: dict | None = None,
                    external: dict | None = None) -> Path:
        root = self._track(self.box / name)
        result = workbench_service.init(str(root))
        self.assertTrue(result["ok"], result)
        agent = json.loads((root / "config" / "agent.json").read_text("utf-8"))
        if projects is not None:
            _write(root / "allowlist.json", {
                "schema_version": 1,
                "defaults": {"mode": "observe", "creation_mode": "pm_created"},
                "projects": projects})
        if external:
            agent = {**agent, **external.pop("agent", {})}
            self._write_external(agent, external)
        _write(root / "config" / "agent.json", agent)
        _write(root / "engine.json", self.engine_doc())
        return root

    def _write_external(self, agent: dict, external: dict):
        if "allowlist" in external:
            allow = external["allowlist"]
            _write(Path(allow["path"]), allow["doc"])
            agent.setdefault("github", {})["allowlist_file"] = allow["path"]
            if "overlay" in external:
                _write(Path(external["overlay"]["path"]), external["overlay"]["doc"])
        if "gh_projects" in external:
            _write(Path(external["gh_projects"]["path"]), external["gh_projects"]["doc"])
            agent.setdefault("github", {})["projects_file"] = external["gh_projects"]["path"]
        if "model_profiles" in external:
            _write(Path(external["model_profiles"]["path"]),
                   external["model_profiles"]["doc"])
            agent.setdefault("models", {})["profiles_file"] = external["model_profiles"]["path"]
        if "roles" in external:
            _write(Path(external["roles"]["path"]), external["roles"]["doc"])
            os.environ["SAFKC_ROLES_FILE"] = str(external["roles"]["path"])

    def engine_doc(self, *, port: int | None = None) -> dict:
        return {"role": "supervisor", "mode": "observe", "state_dir": "data",
                "github": {"source": "none", "poll_interval_s": 3600,
                           "on_hold_labels": ["stage:on-hold"]},
                "engine": {"creation_mode": "pm_created",
                           "launcher_stop_budget_s": 15,
                           "decide_watch_wait_s": 1},
                "workbench_ui": {"enabled": "on", "host": "127.0.0.1",
                                 "port": port or _free_port()},
                "bus": {"port": _free_port()}, "readapi": {"enabled": "off"}}

    def start_root(self, root: Path, *, state_dir: str = "data"):
        runtime = root / state_dir
        agent, _ = deployment_plan.read_doc(root / "config" / "agent.json")
        engine, _ = deployment_plan.read_doc(root / "engine.json")
        spec = migration_start.start_spec(
            root, {"config/agent.json": agent, "engine.json": engine},
            paths={"engine": str(root / "engine.json"),
                   "allowlist": str(root / "allowlist.json")},
            runtime_root=str(runtime))
        proc = _spawn(spec)
        health = _wait_health(runtime)
        self.assertTrue(health, "source launcher did not become healthy")
        return proc, spec

    def export_package(self, root: Path, out: Path, **kwargs) -> Path:
        result = migration.export(root, out=out, **kwargs)
        self.assertTrue(result["ok"], result.get("errors"))
        return Path(result["evidence"]["package"])

    def deploy_package(self, controller_root: Path, source: Path,
                       name: str = "pkg", **kwargs) -> Path:
        package = self.export_package(source, self.box / (name + "-out"), **kwargs)
        incoming = controller_root / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        target = incoming / name
        shutil.move(str(package), str(target))
        return target


class StartSpecUnit(unittest.TestCase):
    def test_start_spec_builds_real_launcher_argv_env_and_display(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "new root"
            target.mkdir()
            docs = {"config/agent.json": {"paths": {"state_dir": "data"},
                                          "github": {"allowlist_file": "allow.json"}},
                    "engine.json": {"github": {"source": "none"}}}
            spec = migration_start.start_spec(target, docs)
            self.assertEqual(spec["argv"][1:4],
                             ["-m", "super_agent.launcher", "--config"])
            self.assertEqual(spec["argv"][4], str(target / "engine.json"))
            self.assertIn("--state-dir", spec["argv"])
            self.assertEqual(spec["argv"][spec["argv"].index("--state-dir") + 1],
                             str(target / "data"))
            self.assertEqual(spec["argv"][spec["argv"].index("--allowlist") + 1],
                             str(target / "allow.json"))
            self.assertEqual(spec["argv"][-1], "run")
            self.assertEqual(set(spec["env"]), {
                "SAFKC_WORKBENCH", "SAFKC_AGENT_CONFIG", "SAFKC_ALLOWLIST"})
            self.assertEqual(spec["env"]["SAFKC_WORKBENCH"], str(target))
            self.assertEqual(spec["env"]["SAFKC_AGENT_CONFIG"],
                             str(target / "config" / "agent.json"))
            self.assertEqual(spec["env"]["SAFKC_ALLOWLIST"],
                             str(target / "allow.json"))
            self.assertIn("-m super_agent.launcher", spec["display_command"])
            self.assertNotIn("super_agent --root", spec["display_command"])
            posix = migration_start.display_command(
                spec["argv"], spec["env"], platform="posix")
            self.assertIn("SAFKC_WORKBENCH='", posix)
            win = migration_start.display_command(
                spec["argv"], spec["env"], platform="nt")
            self.assertIn('set "SAFKC_AGENT_CONFIG=', win)
            self.assertIn("&&", win)

    def test_start_spec_uses_actual_remap_results_and_roles(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "t"
            spec = migration_start.start_spec(
                target, {"config/agent.json": {}, "engine.json": {}},
                paths={"engine": "ext/engine.json", "allowlist": "ext/allow.json",
                       "runtime_root": "state-custom", "roles": "ext/roles.json"})
            self.assertEqual(spec["argv"][4], str(target / "ext" / "engine.json"))
            self.assertEqual(spec["argv"][spec["argv"].index("--state-dir") + 1],
                             str(target / "state-custom"))
            self.assertEqual(spec["env"]["SAFKC_ROLES_FILE"],
                             str(target / "ext" / "roles.json"))

    def test_clean_env_removes_inherited_path_overrides_not_credentials(self):
        from super_agent import agent_config_keys

        env = {"KEEP": "1", "GITHUB_TOKEN": "synthetic-value"}
        for key in migration_start.env_path_keys():
            env[key] = "C:/old"
        env["SAFKC_ALLOWLIST"] = "C:/old/allowlist.json"
        cleaned = migration_start.clean_env(env)
        for key in agent_config_keys.ENV.values():
            self.assertNotIn(key, cleaned)
        self.assertNotIn("SAFKC_ROLES_FILE", cleaned)
        self.assertEqual(cleaned["KEEP"], "1")

    def test_start_command_no_longer_names_missing_console_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            _write(target / "config" / "agent.json", {"paths": {"state_dir": "data"}})
            _write(target / "engine.json", {"github": {"source": "none"}})
            command = migration_restore._start_command(target)
            self.assertNotIn("super_agent --root", command)
            self.assertIn("-m super_agent.launcher", command)
            self.assertIn(str(target), command)


class CleanTargetCli(_Base):
    def test_dry_run_leaves_target_absent_then_restore_start_health_and_page(self):
        source = self.make_source()
        port = json.loads((source / "engine.json").read_text("utf-8"))[
            "workbench_ui"]["port"]
        package = self.export_package(source, self.box / "out")
        target = self._track(self.box / "clean-target")
        dry = migration.restore(package, target, dry_run=True)
        self.assertTrue(dry["ok"], dry.get("errors"))
        self.assertEqual(dry["code"], "dry_run")
        self.assertFalse(target.exists(), "dry-run/restore 前不得创建 target")
        restored = migration.restore(package, target, yes=True)
        self.assertTrue(restored["ok"], restored.get("errors"))
        spec = restored["evidence"]["start_spec"]
        self.assertEqual(spec["argv"][1:4], ["-m", "super_agent.launcher", "--config"])
        self.assertNotIn("super_agent --root", restored["evidence"]["start_command"])
        self.assertEqual(spec["env"]["SAFKC_WORKBENCH"], str(target))
        proc = _spawn(spec)
        health = _wait_health(target / "data")
        self.assertTrue(health, "restored target did not become healthy")
        self.assertEqual(health.get("code_commit"), _git_commit())
        url = _wait_url(target / "data")
        self.assertIn(f":{port}/", url)
        with urllib.request.urlopen(url, timeout=6) as response:
            self.assertEqual(response.status, 200)
        engine = json.loads((target / "engine.json").read_text("utf-8"))
        self.assertEqual(engine["github"]["source"], "none")
        self.assertEqual(engine["workbench_ui"]["port"], port)
        stopped = launcher_stop.stop(target / "data", wait_s=60)
        self.assertTrue(stopped["ok"], stopped)
        snap = json.loads((target / "data" / "health.json").read_text("utf-8"))
        self.assertFalse(snap.get("running"))
        proc.wait(timeout=10)


class BootstrapWebAndExport(_Base):
    def _server(self, root: Path):
        server, token = serve.make_server(
            token="tok-mig", inspect=lambda: view.inspect(root),
            config=(str(root), ""), runtime_root=str(root / "data"))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, token, f"http://127.0.0.1:{server.server_address[1]}"

    def _req(self, origin: str, token: str, path: str, *, data=None, ctype=None):
        url = origin + path + ("&" if "?" in path else "?") + "t=" + token
        request = urllib.request.Request(url, data=data,
                                         method="POST" if data is not None else "GET")
        if ctype:
            request.add_header("Content-Type", ctype)
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def _post_form(self, origin, token, path, fields):
        data = urllib.parse.urlencode(fields).encode("utf-8")
        return self._req(origin, token, path, data=data,
                         ctype="application/x-www-form-urlencoded")

    def test_export_job_stops_source_and_cli_status_reads_controller(self):
        source = self.make_source("src")
        proc, _spec = self.start_root(source)
        preview = jobs.preview_job(source, kind="export")
        self.assertTrue(preview["ok"], preview.get("errors"))
        ev = preview["evidence"]
        self.assertEqual(ev["kind"], "export")
        self.assertIn("migration status --root", ev["query_command"])
        confirmed = jobs.confirm_job(source, ev["job_id"], ev["plan_token"],
                                     launch=False)
        self.assertTrue(confirmed["ok"], confirmed.get("errors"))
        out = migration_worker.run_job(source, ev["job_id"])
        self.assertTrue(out["ok"], out.get("errors"))
        status = jobs.read_status(source, ev["job_id"])
        self.assertEqual(status["state"], "completed")
        self.assertTrue(status["source_stopped"])
        self.assertTrue(status["package_hash"].startswith("sha256:"))
        package = source / "data" / status["package_ref"]
        self.assertTrue(package.is_dir())
        self.assertTrue(deployment_manifest.verify(package)["ok"])
        snap = json.loads((source / "data" / "health.json").read_text("utf-8"))
        self.assertFalse(snap.get("running"))
        self.assertFalse((source / "data" / "engine.pid").exists())
        done = subprocess.run(
            [sys.executable, "-m", "super_agent.migration", "status",
             "--root", str(source), "--job", ev["job_id"], "--json"],
            cwd=str(REPO), capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["state"], "completed")
        self.assertFalse(ev["plan_token"] in json.dumps(status))
        proc.wait(timeout=10)

    def test_bootstrap_page_preview_confirm_detached_worker_receipt(self):
        source = self.make_source("src")
        bootstrap = self._track(self.box / "bootstrap")
        workbench_service.init(str(bootstrap))
        _write(bootstrap / "config" / "agent.json", {
            "schema_version": 1, "paths": {"state_dir": "data"}})
        _write(bootstrap / "engine.json", self.engine_doc())
        package = self.deploy_package(bootstrap, source, "pkg")
        target = self._track(self.box / "web-target")
        _server_obj, token, origin = self._server(bootstrap)
        status_code, html = self._req(origin, token, "/migration")
        self.assertEqual(status_code, 200, html[:200])
        csrf = _hidden(html).get("csrf", "")
        self.assertTrue(csrf)
        status_code, preview_html = self._post_form(
            origin, token, "/migration/preview",
            {"csrf": csrf, "kind": "restore", "package": "incoming/pkg",
             "target": str(target), "history_days": "30", "artifact_days": "7"})
        self.assertEqual(status_code, 200, preview_html[:400])
        hidden = _hidden(preview_html)
        job_id, plan_token = hidden.get("job_id", ""), hidden.get("plan_token", "")
        self.assertTrue(job_id and plan_token)
        self.assertIn("migration status --root", preview_html)
        self.assertFalse(target.exists(), "preview 不得创建 target")
        self.assertEqual(jobs.read_status(bootstrap, job_id)["state"], "previewed")
        status_code, confirm_html = self._post_form(
            origin, token, "/migration/confirm",
            {"csrf": csrf, "job_id": job_id, "plan_token": plan_token})
        self.assertEqual(status_code, 200, confirm_html[:400])
        self.assertIn(job_id, confirm_html)
        deadline = time.monotonic() + 45
        status = {}
        while time.monotonic() < deadline:
            status = jobs.read_status(bootstrap, job_id) or {}
            if status.get("state") in ("completed", "failed"):
                break
            time.sleep(0.25)
        self.assertEqual(status.get("state"), "completed", status)
        self.assertTrue(target.exists())
        receipt = jobs.read_receipt(target)
        self.assertEqual(receipt.get("state"), "completed")
        self.assertEqual(receipt.get("job_id"), job_id)
        self.assertEqual(receipt.get("package_hash"), status.get("package_hash"))
        self.assertNotIn("?t=", receipt.get("target_page_url", ""))
        self.assertFalse((target / "data" / "migration-jobs" / job_id
                          / "status.json").exists())
        # Bootstrap page remains reachable during/after restore and reads state.
        code, again = self._req(origin, token, f"/migration?job={job_id}")
        self.assertEqual(code, 200)
        self.assertIn(job_id, again)
        # Target page reads the completion receipt.
        url_file = target / "data" / "workbench_ui.url"
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and not url_file.is_file():
            time.sleep(0.2)
        target_url = url_file.read_text("utf-8").strip()
        target_token = target_url.split("?t=", 1)[1]
        target_origin = target_url.split("?t=", 1)[0].rsplit("/", 1)[0]
        code, receipt_json = self._req(target_origin, target_token,
                                       "/api/migration.json")
        self.assertEqual(code, 200)
        data = json.loads(receipt_json)
        self.assertEqual(data["receipt"]["job_id"], job_id)
        self.assertEqual(data["receipt"]["state"], "completed")
        code, target_page = self._req(target_origin, target_token, "/migration")
        self.assertIn("完成回执", target_page)
        stopped = launcher_stop.stop(target / "data", wait_s=60)
        self.assertTrue(stopped["ok"], stopped)

    def test_cross_machine_two_stage_jobs_match_package_hash(self):
        source = self.make_source("src")
        proc, _spec = self.start_root(source)
        bootstrap = self._track(self.box / "bootstrap")
        workbench_service.init(str(bootstrap))
        _write(bootstrap / "config" / "agent.json", {
            "schema_version": 1, "paths": {"state_dir": "data"}})
        _write(bootstrap / "engine.json", self.engine_doc())
        preview = jobs.preview_job(source, kind="export")
        ev = preview["evidence"]
        jobs.confirm_job(source, ev["job_id"], ev["plan_token"], launch=False)
        out = migration_worker.run_job(source, ev["job_id"])
        self.assertTrue(out["ok"], out.get("errors"))
        export_status = jobs.read_status(source, ev["job_id"])
        exported = source / "data" / export_status["package_ref"]
        incoming = bootstrap / "incoming"
        incoming.mkdir()
        shutil.copytree(exported, incoming / "pkg")
        target = self._track(self.box / "cross-target")
        pre = jobs.preview_job(bootstrap, kind="restore", package="pkg",
                               target=str(target), require_allowed_package=True)
        self.assertTrue(pre["ok"], pre.get("errors"))
        self.assertEqual(pre["evidence"]["package_hash"],
                         export_status["package_hash"])
        jobs.confirm_job(bootstrap, pre["evidence"]["job_id"],
                         pre["evidence"]["plan_token"], launch=False)
        out = migration_worker.run_job(bootstrap, pre["evidence"]["job_id"])
        self.assertTrue(out["ok"], out.get("errors"))
        restore_status = jobs.read_status(bootstrap, pre["evidence"]["job_id"])
        self.assertEqual(restore_status["state"], "completed")
        self.assertEqual(restore_status["package_hash"],
                         export_status["package_hash"])
        self.assertEqual(jobs.read_receipt(target)["job_id"],
                         pre["evidence"]["job_id"])
        # Each controller keeps only its own status; source root is untouched.
        self.assertIsNotNone(jobs.read_status(source, ev["job_id"]))
        self.assertIsNone(jobs.read_status(bootstrap, ev["job_id"]))
        self.assertIsNone(jobs.read_status(source, pre["evidence"]["job_id"]))
        self.assertTrue((source / "config" / "agent.json").is_file())
        stopped = launcher_stop.stop(target / "data", wait_s=60)
        self.assertTrue(stopped["ok"], stopped)
        proc.wait(timeout=10)

    def test_clone_port_adjustment_starts_target_on_new_port(self):
        source = self.make_source("src")
        proc, _spec = self.start_root(source)
        target = self._track(self.box / "clone-port-target")
        new_port = _free_port()
        preview = jobs.preview_job(
            source, kind="clone", target=str(target),
            remaps={"workbench_ui.port": str(new_port)})
        self.assertTrue(preview["ok"], preview.get("errors"))
        ev = preview["evidence"]
        jobs.confirm_job(source, ev["job_id"], ev["plan_token"], launch=False)
        out = migration_worker.run_job(source, ev["job_id"])
        self.assertTrue(out["ok"], out.get("errors"))
        url = _wait_url(target / "data")
        self.assertIn(f":{new_port}/", url)
        engine = json.loads((target / "engine.json").read_text("utf-8"))
        self.assertEqual(engine["workbench_ui"]["port"], new_port)
        self.assertEqual(jobs.read_receipt(target)["target_page_url"],
                         f"http://127.0.0.1:{new_port}/")
        stopped = launcher_stop.stop(target / "data", wait_s=60)
        self.assertTrue(stopped["ok"], stopped)
        proc.wait(timeout=10)

    def test_clone_job_starts_target_and_keeps_source_root(self):
        source = self.make_source("src")
        proc, _spec = self.start_root(source)
        target = self._track(self.box / "clone-target")
        preview = jobs.preview_job(source, kind="clone", target=str(target))
        self.assertTrue(preview["ok"], preview.get("errors"))
        ev = preview["evidence"]
        jobs.confirm_job(source, ev["job_id"], ev["plan_token"], launch=False)
        out = migration_worker.run_job(source, ev["job_id"])
        self.assertTrue(out["ok"], out.get("errors"))
        status = jobs.read_status(source, ev["job_id"])
        self.assertEqual(status["state"], "completed")
        self.assertTrue(target.exists())
        self.assertTrue((source / "config" / "agent.json").is_file())
        self.assertEqual(jobs.read_receipt(target)["job_id"], ev["job_id"])
        self.assertTrue(_wait_health(target / "data"))
        source_snap = json.loads((source / "data" / "health.json").read_text("utf-8"))
        self.assertFalse(source_snap.get("running"))
        stopped = launcher_stop.stop(target / "data", wait_s=60)
        self.assertTrue(stopped["ok"], stopped)
        proc.wait(timeout=10)


class RuntimeRootLocksAndFailures(_Base):
    def _fake_start(self, *, page_url="http://127.0.0.1:9/"):
        def fake(target, package, request):
            from super_agent.workbench_result import result

            return result("migration_start", evidence={
                "pid": 0, "page_url": page_url,
                "postcheck": {"ok": True, "findings": []},
                "start_spec": {"display_command": ""}})
        return fake

    def test_controller_state_uses_configured_state_dir(self):
        from super_agent.workbench_result import result

        source = self.make_source("src")
        bootstrap = self._track(self.box / "bootstrap")
        workbench_service.init(str(bootstrap))
        _write(bootstrap / "config" / "agent.json", {
            "schema_version": 1, "paths": {"state_dir": "state-x"}})
        _write(bootstrap / "engine.json", self.engine_doc())
        self.deploy_package(bootstrap, source, "pkg")
        target = self.box / "custom-target"
        pre = jobs.preview_job(bootstrap, kind="restore", package="pkg",
                               target=str(target), require_allowed_package=True)
        self.assertTrue(pre["ok"], pre.get("errors"))
        ev = pre["evidence"]
        job_path = bootstrap / "state-x" / "migration-jobs" / ev["job_id"]
        self.assertTrue((job_path / "status.json").is_file())
        self.assertFalse((bootstrap / "data" / "migration-jobs").exists())
        jobs.confirm_job(bootstrap, ev["job_id"], ev["plan_token"], launch=False)
        done = subprocess.run(
            [sys.executable, "-m", "super_agent.migration", "status",
             "--root", str(bootstrap), "--job", ev["job_id"], "--json"],
            cwd=str(REPO), capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["state"], "confirmed")

    def test_maintenance_lock_blocks_export_job_and_config_write(self):
        source = self.make_source("src")
        runtime = source / "data"
        with maintenance.maintenance_lock(runtime, job_id="held",
                                          purpose="migration"):
            pre = jobs.preview_job(source, kind="export")
            self.assertTrue(pre["ok"], pre.get("errors"))
            ev = pre["evidence"]
            jobs.confirm_job(source, ev["job_id"], ev["plan_token"], launch=False)
            out = migration_worker.run_job(source, ev["job_id"])
            self.assertFalse(out["ok"])
            status = jobs.read_status(source, ev["job_id"])
            self.assertEqual(status["state"], "failed")
            self.assertEqual(status["code"], "maintenance_busy")
            doc = json.loads((source / "config" / "agent.json").read_text("utf-8"))
            blocked = config_service.preview(source, doc, "display_tz_update",
                                             {"display_tz": "UTC"})
            self.assertEqual(blocked["code"], "maintenance_busy")
        self.assertFalse((runtime / "migration-jobs" / ev["job_id"]
                          / "package").exists())

    def test_two_controllers_same_empty_target_only_one_restores(self):
        from super_agent.workbench_result import result

        source = self.make_source("src")
        controllers = []
        for name in ("b1", "b2"):
            root = self._track(self.box / name)
            workbench_service.init(str(root))
            _write(root / "config" / "agent.json", {
                "schema_version": 1, "paths": {"state_dir": "data"}})
            _write(root / "engine.json", self.engine_doc())
            self.deploy_package(root, source, "pkg")
            controllers.append(root)
        target = self._track(self.box / "race-target")
        entered, release = threading.Event(), threading.Event()
        real_restore = migration_worker._restore_target

        def slow_restore(package, target_path, preview, request):
            entered.set()
            release.wait(15)
            return real_restore(package, target_path, preview, request)

        def fake_start(target_path, package, request):
            return result("migration_start", evidence={
                "pid": 0, "page_url": "http://127.0.0.1:9/",
                "postcheck": {"ok": True, "findings": []}})

        previews = []
        for root in controllers:
            pre = jobs.preview_job(root, kind="restore", package="pkg",
                                   target=str(target),
                                   require_allowed_package=True)
            self.assertTrue(pre["ok"], pre.get("errors"))
            jobs.confirm_job(root, pre["evidence"]["job_id"],
                             pre["evidence"]["plan_token"], launch=False)
            previews.append(pre["evidence"])
        winner_box: dict = {}

        def run_one():
            winner_box["out"] = migration_worker.run_job(
                controllers[0], previews[0]["job_id"],
                hooks={"restore_target": slow_restore,
                       "start_target": fake_start})

        thread = threading.Thread(target=run_one)
        thread.start()
        self.assertTrue(entered.wait(15))
        loser = migration_worker.run_job(
            controllers[1], previews[1]["job_id"],
            hooks={"start_target": fake_start})
        release.set()
        thread.join(20)
        self.assertTrue(winner_box["out"]["ok"], winner_box["out"].get("errors"))
        self.assertFalse(loser["ok"])
        self.assertEqual(loser["code"], "maintenance_busy")
        win_status = jobs.read_status(controllers[0], previews[0]["job_id"])
        lose_status = jobs.read_status(controllers[1], previews[1]["job_id"])
        self.assertEqual(win_status["state"], "completed")
        self.assertEqual(lose_status["state"], "failed")
        self.assertEqual(lose_status["code"], "maintenance_busy")
        self.assertEqual(jobs.read_receipt(target)["job_id"],
                         previews[0]["job_id"])
        self.assertFalse((target / "data" / "migration-jobs"
                          / previews[1]["job_id"]).exists())

    def test_preview_state_change_is_plan_stale(self):
        source = self.make_source("src")
        bootstrap = self._track(self.box / "bootstrap")
        workbench_service.init(str(bootstrap))
        _write(bootstrap / "config" / "agent.json", {
            "schema_version": 1, "paths": {"state_dir": "data"}})
        _write(bootstrap / "engine.json", self.engine_doc())
        self.deploy_package(bootstrap, source, "pkg")
        target = self.box / "stale-target"
        pre = jobs.preview_job(bootstrap, kind="restore", package="pkg",
                               target=str(target), require_allowed_package=True)
        self.assertTrue(pre["ok"], pre.get("errors"))
        ev = pre["evidence"]
        jobs.confirm_job(bootstrap, ev["job_id"], ev["plan_token"], launch=False)
        _write(target / "keep.txt", {"x": 1})
        out = migration_worker.run_job(bootstrap, ev["job_id"])
        self.assertFalse(out["ok"])
        status = jobs.read_status(bootstrap, ev["job_id"])
        self.assertEqual(status["code"], "plan_stale")
        self.assertEqual(json.loads((target / "keep.txt").read_text("utf-8")),
                         {"x": 1})

    def test_stop_failure_fails_before_export(self):
        from super_agent.workbench_result import result

        source = self.make_source("src")
        pre = jobs.preview_job(source, kind="export")
        ev = pre["evidence"]
        jobs.confirm_job(source, ev["job_id"], ev["plan_token"], launch=False)
        out = migration_worker.run_job(source, ev["job_id"], hooks={
            "stop_source": lambda src, runtime: {
                "ok": False, "stopped": False, "was_running": True,
                "reason": "simulated stop refusal"}})
        self.assertFalse(out["ok"])
        status = jobs.read_status(source, ev["job_id"])
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["code"], "stop_failed")
        self.assertFalse((source / "data" / "migration-jobs" / ev["job_id"]
                          / "package").exists())

    def test_export_failure_restarts_source(self):
        from super_agent.workbench_result import result

        source = self.make_source("src")
        proc, _spec = self.start_root(source)
        pre = jobs.preview_job(source, kind="export")
        ev = pre["evidence"]
        jobs.confirm_job(source, ev["job_id"], ev["plan_token"], launch=False)
        out = migration_worker.run_job(source, ev["job_id"], hooks={
            "export_package": lambda src, job_path, request: result(
                "migration_export", ok=False, code="export_failed",
                errors=["simulated export failure"])})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "export_failed")
        status = jobs.read_status(source, ev["job_id"])
        self.assertTrue(status.get("source_restarted"), status)
        self.assertTrue(_wait_health(source / "data"),
                        "source should be restarted after an export failure")
        proc.wait(timeout=10)

    def test_move_failure_rolls_back_and_restarts_source(self):
        source = self.make_source("src")
        proc, _spec = self.start_root(source)
        target = self.box / "move-fail-target"
        pre = jobs.preview_job(source, kind="clone", target=str(target))
        ev = pre["evidence"]
        jobs.confirm_job(source, ev["job_id"], ev["plan_token"], launch=False)

        def boom(stage, dest, created):
            raise OSError("simulated move failure")

        original = migration.commit.move_in
        migration.commit.move_in = boom
        try:
            out = migration_worker.run_job(source, ev["job_id"])
        finally:
            migration.commit.move_in = original
        self.assertFalse(out["ok"])
        status = jobs.read_status(source, ev["job_id"])
        self.assertEqual(status["state"], "failed")
        self.assertEqual(status["code"], "import_failed")
        self.assertTrue(status.get("rollback", {}).get("ok"), status)
        self.assertTrue(status.get("source_restarted"), status)
        self.assertFalse(target.exists(), "failed move must leave clean target absent")
        self.assertTrue(_wait_health(source / "data"))
        proc.wait(timeout=10)

    def test_start_failure_rolls_back_target_and_restarts_source(self):
        from super_agent.workbench_result import result

        source = self.make_source("src")
        proc, _spec = self.start_root(source)
        target = self.box / "start-fail-target"
        pre = jobs.preview_job(source, kind="clone", target=str(target))
        ev = pre["evidence"]
        jobs.confirm_job(source, ev["job_id"], ev["plan_token"], launch=False)
        out = migration_worker.run_job(source, ev["job_id"], hooks={
            "start_target": lambda target_path, package, request: result(
                "migration_start", ok=False, code="start_failed",
                errors=["simulated start failure"])})
        self.assertFalse(out["ok"])
        status = jobs.read_status(source, ev["job_id"])
        self.assertEqual(status["code"], "start_failed")
        self.assertTrue(status.get("rollback", {}).get("ok"), status)
        self.assertFalse(status.get("manual_needed"))
        self.assertTrue(status.get("source_restarted"), status)
        self.assertFalse(target.exists())
        self.assertTrue(_wait_health(source / "data"))
        proc.wait(timeout=10)

    def test_incomplete_rollback_is_reported_as_manual(self):
        from super_agent.workbench_result import result

        source = self.make_source("src")
        bootstrap = self._track(self.box / "bootstrap")
        workbench_service.init(str(bootstrap))
        _write(bootstrap / "config" / "agent.json", {
            "schema_version": 1, "paths": {"state_dir": "data"}})
        _write(bootstrap / "engine.json", self.engine_doc())
        self.deploy_package(bootstrap, source, "pkg")
        target = self.box / "manual-target"
        pre = jobs.preview_job(bootstrap, kind="restore", package="pkg",
                               target=str(target), require_allowed_package=True)
        ev = pre["evidence"]
        jobs.confirm_job(bootstrap, ev["job_id"], ev["plan_token"], launch=False)
        out = migration_worker.run_job(bootstrap, ev["job_id"], hooks={
            "start_target": lambda target_path, package, request: result(
                "migration_start", ok=False, code="start_failed",
                errors=["simulated start failure"]),
            "rollback_target": lambda target_path, package, request, snap: {
                "ok": False, "removed": [], "leftovers": ["config/agent.json"],
                "manual_needed": True}})
        self.assertFalse(out["ok"])
        status = jobs.read_status(bootstrap, ev["job_id"])
        self.assertTrue(status.get("manual_needed"))
        self.assertIn("人工", status.get("manual_error", ""))
        self.assertTrue(target.exists())


class ExternalMembersAndSensitivity(_Base):
    def _external_source(self) -> tuple[Path, dict]:
        ext = self.box / "ext"
        ext.mkdir()
        old_cwd = self.box / "old-project"
        new_cwd = self.box / "new-project"
        old_rules = self.box / "old-rules"
        new_rules = self.box / "new-rules"
        old_fx = self.box / "old-fixture.json"
        new_fx = self.box / "new-fixture.json"
        for path in (old_cwd, new_cwd, old_rules, new_rules):
            path.mkdir()
        _write(old_fx, {"old": True})
        _write(new_fx, {"new": True})
        _write(old_rules / "worker.md", "# worker\n")
        allow = {"schema_version": 1,
                 "defaults": {"mode": "observe", "creation_mode": "pm_created"},
                 "projects": {"alpha": {
                     "repo": "owner/alpha", "cwd": str(old_cwd),
                     "rules_root": str(old_rules), "issues": [1],
                     "credential": "auth/projects/alpha.env",
                     "source": {"provider": "fixture", "options": {
                         "fixture": str(old_fx),
                         "credential_ref": "auth/projects/alpha.env",
                         "other_option": str(old_fx)}}}}}
        external = {
            "allowlist": {"path": str(ext / "allow.json"), "doc": allow},
            "overlay": {"path": str(ext / "allow.local.json"),
                        "doc": {"projects": {"alpha": {"mode": "assist"}}}},
            "gh_projects": {"path": str(ext / "gh.json"),
                            "doc": {"projects": {"alpha": "owner/alpha"}}},
            "model_profiles": {
                "path": str(ext / "models.json"),
                "doc": {"schema_version": 1,
                        "rotation": [{"model": "m", "effort": "high"}],
                        "profiles": {"qa": {"model": "m", "effort": "high"}}}},
            "roles": {"path": str(ext / "roles.json"),
                      "doc": {"roles": {"qa": {"aliases": ["qq"], "prefix": "QA"}}}},
        }
        source = self.make_source("ext-src", external=external)
        remaps = {
            "allowlist": str(self.box / "t" / "allow.json"),
            "overlay": str(self.box / "t" / "allow.local.json"),
            "gh_projects": str(self.box / "t" / "gh.json"),
            "model_profiles": str(self.box / "t" / "models.json"),
            "roles": str(self.box / "t" / "roles.json"),
            str(old_cwd): str(new_cwd),
            str(old_rules): str(new_rules),
            str(old_fx): str(new_fx),
        }
        return source, remaps

    def test_external_members_remap_and_parity_with_cli(self):
        from super_agent.workbench_result import result

        source, remaps = self._external_source()
        package = self.export_package(source, self.box / "out")
        bootstrap = self._track(self.box / "bootstrap")
        workbench_service.init(str(bootstrap))
        _write(bootstrap / "config" / "agent.json", {
            "schema_version": 1, "paths": {"state_dir": "data"}})
        _write(bootstrap / "engine.json", self.engine_doc())
        incoming = bootstrap / "incoming"
        incoming.mkdir()
        shutil.copytree(package, incoming / "pkg")
        target = self.box / "ext-target"
        dry = migration.restore(package, target, dry_run=True, remaps=remaps)
        pre = jobs.preview_job(bootstrap, kind="restore", package="pkg",
                               target=str(target), remaps=remaps,
                               require_allowed_package=True)
        self.assertTrue(pre["ok"], pre.get("errors"))
        ev = pre["evidence"]
        for key in ("conflicts", "unresolved", "rewritten_files"):
            self.assertEqual(ev.get(key), dry["evidence"].get(key), key)
        jobs.confirm_job(bootstrap, ev["job_id"], ev["plan_token"], launch=False)
        out = migration_worker.run_job(bootstrap, ev["job_id"], hooks={
            "start_target": lambda t, p, r: result("migration_start", evidence={
                "pid": 0, "page_url": "http://127.0.0.1:9/",
                "postcheck": {"ok": True, "findings": []}})})
        self.assertTrue(out["ok"], out.get("errors"))
        tdir = self.box / "t"
        for name in ("allow.json", "allow.local.json", "gh.json", "models.json",
                     "roles.json"):
            self.assertTrue((tdir / name).is_file(), name)
        agent = json.loads((target / "config" / "agent.json").read_text("utf-8"))
        self.assertEqual(Path(agent["github"]["allowlist_file"]).resolve(),
                         (tdir / "allow.json").resolve())
        self.assertEqual(Path(agent["github"]["projects_file"]).resolve(),
                         (tdir / "gh.json").resolve())
        self.assertEqual(Path(agent["models"]["profiles_file"]).resolve(),
                         (tdir / "models.json").resolve())
        entry = json.loads((tdir / "allow.json").read_text("utf-8"))["projects"]["alpha"]
        self.assertEqual(Path(entry["cwd"]).resolve(),
                         (self.box / "new-project").resolve())
        self.assertEqual(Path(entry["rules_root"]).resolve(),
                         (self.box / "new-rules").resolve())
        self.assertEqual(Path(entry["source"]["options"]["fixture"]).resolve(),
                         (self.box / "new-fixture.json").resolve())
        self.assertEqual(entry["source"]["options"]["other_option"],
                         str(self.box / "old-fixture.json"))
        self.assertEqual(entry["credential"], "auth/projects/alpha.env")
        spec = json.loads((target / "projects" / "alpha" / "spec.json").read_text("utf-8"))
        self.assertEqual(Path(spec["rules_root"]).resolve(),
                         (self.box / "new-rules").resolve())
        self.assertTrue((self.box / "new-rules" / "worker.md").is_file())
        self.assertFalse((target / "allowlist.json").exists(),
                         "外部 allowlist 不应落根内副本")
        self.assertNotIn("?t=", jobs.read_receipt(target).get("target_page_url", ""))

    def test_missing_remap_refused_same_way_by_cli_and_job_preview(self):
        source, _remaps = self._external_source()
        package = self.export_package(source, self.box / "out")
        bootstrap = self._track(self.box / "bootstrap")
        workbench_service.init(str(bootstrap))
        _write(bootstrap / "config" / "agent.json", {
            "schema_version": 1, "paths": {"state_dir": "data"}})
        _write(bootstrap / "engine.json", self.engine_doc())
        incoming = bootstrap / "incoming"
        incoming.mkdir()
        shutil.copytree(package, incoming / "pkg")
        target = self.box / "refused-target"
        dry = migration.restore(package, target, dry_run=True)
        pre = jobs.preview_job(bootstrap, kind="restore", package="pkg",
                               target=str(target), require_allowed_package=True)
        self.assertFalse(dry["ok"])
        self.assertFalse(pre["ok"])
        self.assertEqual(pre["evidence"]["conflicts"], dry["evidence"]["conflicts"])
        self.assertEqual(pre["evidence"]["unresolved"], dry["evidence"]["unresolved"])
        self.assertEqual(pre["evidence"]["rewritten_files"],
                         dry["evidence"]["rewritten_files"])
        self.assertTrue(pre["evidence"]["unresolved"])
        self.assertFalse(target.exists())

    def test_init_target_conflicts_are_shown_not_bypassed(self):
        source = self.make_source("src")
        package = self.export_package(source, self.box / "out")
        target = self._track(self.box / "initialized-target")
        workbench_service.init(str(target))
        dry = migration.restore(package, target, dry_run=True)
        self.assertFalse(dry["ok"])
        self.assertTrue(dry["evidence"]["conflicts"])
        bootstrap = self._track(self.box / "bootstrap")
        workbench_service.init(str(bootstrap))
        _write(bootstrap / "config" / "agent.json", {
            "schema_version": 1, "paths": {"state_dir": "data"}})
        _write(bootstrap / "engine.json", self.engine_doc())
        incoming = bootstrap / "incoming"
        incoming.mkdir()
        shutil.copytree(package, incoming / "pkg")
        pre = jobs.preview_job(bootstrap, kind="restore", package="pkg",
                               target=str(target), require_allowed_package=True)
        self.assertFalse(pre["ok"])
        self.assertTrue(pre["evidence"]["conflicts"])

    def test_password_hash_follows_sensitive_policy_and_roles_restore(self):
        from super_agent.workbench_result import result

        source = self.make_source("ui-src")
        _write(source / "config" / "workbench_ui.json", {
            "workbench_ui": {"leftover_days": 5,
                             "password_hash": SYNTHETIC_HASH}})
        ordinary = self.export_package(source, self.box / "ordinary")
        ui_ordinary = json.loads((ordinary / "control" / "config"
                                  / "workbench_ui.json").read_text("utf-8"))
        self.assertNotIn("password_hash", ui_ordinary["workbench_ui"])
        self.assertEqual(ui_ordinary["workbench_ui"]["leftover_days"], 5)
        sensitive = self.export_package(source, self.box / "sensitive",
                                        include_sensitive=True)
        ui_sensitive = json.loads((sensitive / "control" / "config"
                                   / "workbench_ui.json").read_text("utf-8"))
        self.assertEqual(ui_sensitive["workbench_ui"]["password_hash"],
                         SYNTHETIC_HASH)
        bootstrap = self._track(self.box / "bootstrap")
        workbench_service.init(str(bootstrap))
        _write(bootstrap / "config" / "agent.json", {
            "schema_version": 1, "paths": {"state_dir": "data"}})
        _write(bootstrap / "engine.json", self.engine_doc())
        incoming = bootstrap / "incoming"
        incoming.mkdir()
        shutil.copytree(ordinary, incoming / "ordinary")
        shutil.copytree(sensitive, incoming / "sensitive")
        for name, expect_hash in (("ordinary", False), ("sensitive", True)):
            target = self.box / f"ui-target-{name}"
            pre = jobs.preview_job(bootstrap, kind="restore", package=name,
                                   target=str(target),
                                   include_sensitive=(name == "sensitive"),
                                   require_allowed_package=True)
            self.assertTrue(pre["ok"], pre.get("errors"))
            ev = pre["evidence"]
            jobs.confirm_job(bootstrap, ev["job_id"], ev["plan_token"],
                             launch=False)
            out = migration_worker.run_job(bootstrap, ev["job_id"], hooks={
                "start_target": lambda t, p, r: result("migration_start", evidence={
                    "pid": 0, "page_url": "http://127.0.0.1:9/",
                    "postcheck": {"ok": True, "findings": []}})})
            self.assertTrue(out["ok"], out.get("errors"))
            written = json.loads((target / "config" / "workbench_ui.json")
                                 .read_text("utf-8"))["workbench_ui"]
            if expect_hash:
                self.assertEqual(written.get("password_hash"), SYNTHETIC_HASH)
            else:
                self.assertNotIn("password_hash", written)
            self.assertEqual(written["leftover_days"], 5)
            job_dir = bootstrap / "data" / "migration-jobs" / ev["job_id"]
            text = "".join(path.read_text("utf-8", "replace")
                           for path in job_dir.rglob("*") if path.is_file()
                           and path.suffix in (".json", ".jsonl")
                           and path.name not in ("plan.json", "request.json"))
            self.assertNotIn(SYNTHETIC_HASH, text)


if __name__ == "__main__":
    unittest.main()
