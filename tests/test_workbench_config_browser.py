"""Browser configuration closed loop, signed plans, uploads and locks (V5 M3)."""
from __future__ import annotations

import hashlib
import html as html_mod
import json
import os
import re
import socket
import stat
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

from page_support import bind_workbench_env

from super_agent import (
    config,
    listener_config,
    workbench_config_capabilities as caps,
    workbench_config_signing as signing,
    workbench_config_transfer as transfer,
    workbench_config_service as service,
    workbench_maintenance as maintenance,
    workbench_service,
    workbench_ui_config_route as cfg_route,
    workbench_ui_csrf as csrf_mod,
    workbench_ui_serve as serve,
    workbench_ui_view as view,
)

AGENT = {"schema_version": 1, "paths": {"state_dir": "data"},
         "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"}}
ALLOWLIST = {"schema_version": 1,
             "defaults": {"mode": "observe", "creation_mode": "pm_created"},
             "projects": {"demo": {"repo": "owner/demo", "cwd": ".", "mode": "observe",
                                   "creation_mode": "pm_created", "issues": [1],
                                   "actions": ["collect"], "roles": ["worker"],
                                   "at_mode": False}}}
SYNTHETIC = "gh" + "p_" + "a" * 30


def _json(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def _hidden(html: str) -> dict:
    found = dict(re.findall(
        r'<input type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', html))
    return {key: html_mod.unescape(value) for key, value in found.items()}


def _csrf(html: str) -> str:
    match = re.search(r'name="csrf" value="([^"]*)"', html)
    return match.group(1) if match else ""


class _Base(unittest.TestCase):
    state_dir = "data"

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "wb"
        self.restore_env = bind_workbench_env()
        self.addCleanup(self.restore_env)
        self.addCleanup(self._tmp.cleanup)
        workbench_service.init(str(self.root))
        agent = {**AGENT, "paths": {"state_dir": self.state_dir}}
        _json(self.root / "config" / "agent.json", agent)
        _json(self.root / "allowlist.json", ALLOWLIST)
        _json(self.root / "engine.json", {})
        self.server, self.token = serve.make_server(
            token="tok-browser", inspect=lambda: view.inspect(self.root),
            config=(str(self.root), ""))
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"

    def doc(self, name="agent.json") -> dict:
        return json.loads((self.root / "config" / name).read_text(encoding="utf-8"))

    def req(self, path, *, data=None, ctype=None, method=None, headers=None,
            token=None, raw=False):
        url = self.origin + path
        tok = self.token if token is None else token
        if tok:
            url += ("&" if "?" in url else "?") + "t=" + tok
        request = urllib.request.Request(
            url, data=data, method=method or ("POST" if data is not None else "GET"))
        if ctype:
            request.add_header("Content-Type", ctype)
        for name, value in (headers or {}).items():
            request.add_header(name, value)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                body = response.read()
                return (response.status, body if raw else body.decode("utf-8", "replace"),
                        dict(response.headers))
        except urllib.error.HTTPError as exc:
            body = exc.read()
            return (exc.code, body if raw else body.decode("utf-8", "replace"),
                    dict(exc.headers))

    def form(self, path, fields: dict, *, headers=None):
        data = urllib.parse.urlencode(fields).encode("utf-8")
        return self.req(path, data=data,
                        ctype="application/x-www-form-urlencoded", headers=headers)

    def page_csrf(self, path="/config/write") -> tuple[str, str]:
        status, html, _ = self.req(path)
        self.assertEqual(status, 200, html[:200])
        return html, _csrf(html)

    def preview(self, operation, fields, *, extra=None, expect=200):
        _html, csrf = self.page_csrf()
        payload = {"csrf": csrf, **fields, **(extra or {})}
        status, html, _ = self.form(f"/config/write/{operation}/preview", payload)
        if expect is not None:
            self.assertEqual(status, expect, html[:500])
        return html, _hidden(html)

    def apply_hidden(self, operation, hidden, *, expect=200):
        status, html, _ = self.form(f"/config/write/{operation}/apply", hidden)
        if expect is not None:
            self.assertEqual(status, expect, html[:500])
        return html

    def preview_apply(self, operation, fields, *, extra=None):
        html, hidden = self.preview(operation, fields, extra=extra)
        self.assertTrue(hidden.get("plan_token"), html[:500])
        result = self.apply_hidden(operation, hidden)
        return html, hidden, result


class BrowserForms(_Base):
    def test_forms_carry_csrf_hidden_field_and_current_origin(self):
        html, csrf = self.page_csrf()
        self.assertTrue(csrf)
        self.assertIn(f'action="{self.origin}/config/write/project_add/preview"', html)
        self.assertIn(f"{self.origin}/api/config/project_add/preview.json", html)
        self.assertNotIn("127.0.0.1:58733/api/config", html,
                         "curl 示例仍是硬编码 58733")
        self.assertIn('name="csrf"', html)
        self.assertIn("<button", html)
        for operation in caps.operations("form"):
            self.assertIn(f'aria-labelledby="{operation}-', html)
        for operation in caps.operations("import"):
            self.assertIn(f'aria-labelledby="{operation}-', html)
        self.assertIn("<form", html)
        self.assertIn('method="post"', html)

    def test_missing_csrf_is_refused_and_header_is_not_needed(self):
        html, csrf = self.page_csrf()
        status, body, _ = self.form(
            "/config/write/project_add/preview",
            {"name": "acme", "repo": "acme/acme", "cwd": "."})
        self.assertEqual(status, 403, body[:200])
        status, body, _ = self.form(
            "/config/write/project_add/preview",
            {"csrf": csrf, "name": "acme", "repo": "acme/acme", "cwd": "."})
        self.assertEqual(status, 200, body[:200])
        self.assertIn("acme", body)

    def test_project_add_form_preview_then_apply_writes(self):
        html, hidden, result = self.preview_apply(
            "project_add", {"name": "acme", "repo": "acme/acme", "cwd": ".",
                            "mode": "observe", "creation_mode": "pm_created",
                            "issues": "3,4", "actions": "collect,reconcile",
                            "roles": "worker,qa", "at_mode": "true"})
        self.assertIn("逐文件", html)
        self.assertIn("plan_hash", html)
        self.assertIn("已写入", result)
        table = json.loads((self.root / "allowlist.json").read_text("utf-8"))
        entry = table["projects"]["acme"]
        self.assertEqual(entry["issues"], [3, 4])
        self.assertEqual(entry["actions"], ["collect", "reconcile"])
        self.assertEqual(entry["roles"], ["worker", "qa"])
        self.assertIs(entry["at_mode"], True)

    def test_project_update_fields_and_credential_pointer_confirm(self):
        html, hidden, result = self.preview_apply(
            "project_update", {"name": "demo", "mode": "assist", "cwd": "work",
                               "issues": "7,8", "actions": "collect",
                               "roles": "worker", "at_mode": "false",
                               "rules_root": "rules", "agent_runtime": "kimi_code",
                               "source": '{"provider":"github","options":{"fixture":"fx"}}'})
        self.assertIn("已写入", result)
        entry = json.loads((self.root / "allowlist.json").read_text("utf-8"))["projects"]["demo"]
        self.assertEqual(entry["mode"], "assist")
        self.assertEqual(entry["cwd"], "work")
        self.assertEqual(entry["issues"], [7, 8])
        self.assertEqual(entry["rules_root"], "rules")
        self.assertEqual(entry["agent_runtime"], "kimi_code")
        self.assertEqual(entry["source"]["provider"], "github")
        html, hidden = self.preview(
            "project_update", {"name": "demo", "credential": "auth/projects/demo.env"})
        self.assertIn("高风险", html)
        refused = self.form(f"/config/write/project_update/apply", hidden)
        self.assertEqual(refused[0], 400, refused[1][:300])
        self.assertIn("confirm_credential_change", refused[1])
        html, hidden = self.preview(
            "project_update", {"name": "demo", "credential": "auth/projects/demo.env",
                               "confirm_credential_change": "true"})
        ok = self.apply_hidden("project_update", hidden)
        self.assertIn("已写入", ok)
        entry = json.loads((self.root / "allowlist.json").read_text("utf-8"))["projects"]["demo"]
        self.assertEqual(entry["credential"], "auth/projects/demo.env")
        html, _hidden = self.preview(
            "project_update", {"name": "demo", "credential": SYNTHETIC}, expect=400)
        self.assertIn("密钥正文", html)

    def test_role_aliases_are_split_not_iterated_as_characters(self):
        target = self.base / "roles.local.json"
        saved = os.environ.get("SAFKC_ROLES_FILE")
        os.environ["SAFKC_ROLES_FILE"] = str(target)
        self.addCleanup(lambda: os.environ.pop("SAFKC_ROLES_FILE", None)
                        if saved is None else os.environ.__setitem__("SAFKC_ROLES_FILE", saved))
        html, hidden, result = self.preview_apply(
            "role_update", {"role": "qa", "aliases": "qq, qa2", "prefix": "QQ"})
        self.assertIn("已写入", result)
        written = json.loads(target.read_text("utf-8"))["roles"]["qa"]
        self.assertEqual(written["aliases"], ["qq", "qa2"])
        self.assertEqual(written["prefix"], "QQ")

    def test_gh_projects_form_and_cross_source_conflict(self):
        _html, hidden, result = self.preview_apply(
            "gh_projects_update", {"project": "demo", "repo": "owner/demo"})
        self.assertIn("已写入", result)
        gh = json.loads((self.root / "config" / "gh_projects.json").read_text("utf-8"))
        self.assertEqual(gh["projects"]["demo"], "owner/demo")
        html, _hidden = self.preview(
            "gh_projects_update", {"project": "demo", "repo": "evil/elsewhere"},
            expect=409)
        self.assertIn("sources_disagree", html)
        html, hidden, result = self.preview_apply(
            "gh_projects_update", {"project": "demo", "remove": "true"})
        gh = json.loads((self.root / "config" / "gh_projects.json").read_text("utf-8"))
        self.assertNotIn("demo", gh["projects"])

    def test_display_tz_form_writes_actual_engine_config(self):
        _html, hidden, result = self.preview_apply(
            "display_tz_update", {"display_tz": "UTC"})
        self.assertIn("已写入", result)
        engine = json.loads((self.root / "engine.json").read_text("utf-8"))
        self.assertEqual(engine["display_tz"], "UTC")
        self.assertIn("saved_value", result)
        self.assertIn("UTC", result)


class PortsAndEngine(_Base):
    def test_engine_update_writes_ports_and_applies_validation(self):
        wanted = self._free_port()
        _html, hidden, result = self.preview_apply(
            "engine_update", {"bus.port": str(wanted), "workbench_ui.port": str(wanted + 1)
                              if wanted < 65535 else "65534",
                              "readapi.enabled": "off"})
        self.assertIn("已写入", result)
        engine = json.loads((self.root / "engine.json").read_text("utf-8"))
        self.assertEqual(engine["bus"]["port"], wanted)
        effective = config.load(str(self.root / "engine.json"))
        self.assertEqual(effective["bus"]["port"], wanted)

    def _free_port(self) -> int:
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def test_invalid_ports_hosts_and_enabled_vocabulary(self):
        for bad in (0, 70000, True, "58900"):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.validate({**config.load(), "bus": {"port": bad}})
        for section in ("readapi", "workbench_ui"):
            with self.subTest(section=section), self.assertRaises(config.ConfigError):
                cfg = config.load()
                cfg[section] = {"host": "0.0.0.0"}
                config.validate(cfg)
            with self.subTest(enabled=section), self.assertRaises(config.ConfigError):
                cfg = config.load()
                cfg[section] = {"enabled": "maybe"}
                config.validate(cfg)
        for off in ("off", "none", "0", "false", False):
            cfg = config.load()
            cfg["workbench_ui"] = {"enabled": off}
            self.assertFalse(listener_config.enabled(cfg["workbench_ui"]["enabled"]))
            config.validate(cfg)

    def test_port_conflicts_classified_and_closed_leg_does_not_block(self):
        html, _hidden = self.preview(
            "engine_update", {"bus.port": "59001", "engine.at_question_port": "59001"},
            expect=400)
        self.assertIn("port_conflict", html)
        self.assertIn("配置内端口重复", html)
        _html, hidden = self.preview(
            "engine_update", {"bus.port": "59002", "readapi.enabled": "off",
                              "readapi.port": "59002"})
        self.assertIn("确认写入", _html)
        holder = socket.socket()
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        occupied = holder.getsockname()[1]
        try:
            html, _hidden = self.preview(
                "engine_update", {"workbench_ui.port": str(occupied)}, expect=400)
            self.assertIn("port_conflict", html)
            self.assertIn("被其他进程占用", html)
        finally:
            holder.close()

    def test_current_process_port_is_not_external_conflict(self):
        html, _hidden = self.preview(
            "engine_update", {"workbench_ui.port": str(self.port)})
        self.assertNotIn("port_conflict", html)
        self.assertIn("确认写入", html)

    def test_readapi_invalid_port_is_not_silently_defaulted(self):
        from super_agent import launcher
        from super_agent.store import Store

        class Dummy:
            def run_once(self):
                return {"ok": True}

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(Path(tmp.name) / "data")
        rn = launcher.build_runner(
            {"engine": {"launcher_stop_budget_s": 2},
             "github": {"poll_interval_s": 3600},
             "readapi": {"port": "not-a-port"}},
            store, engine=Dummy(), enable_wss=False, enable_decide_watch=False,
            enable_at=False, enable_reporter=False, enable_workbench_ui=False,
            enable_readapi=True, keep={})
        row = rn.component("readapi")
        self.assertFalse(row.enabled)
        self.assertIn("readapi.port", row.health.last_error)
        from super_agent.launcher_parts import at_service

        made, reason = at_service.build_at_service(
            {"engine": {"at_question_port": True}}, store)
        self.assertIsNone(made)
        self.assertIn("engine.at_question_port", reason)


class ModelsThresholdsCredentials(_Base):
    def test_rotation_form_writes_global_rotation_and_refuses_project(self):
        _html, hidden, result = self.preview_apply(
            "model_rotation_update", {"rotation": "m-one,high\nm-two,low"})
        self.assertIn("已写入", result)
        table = json.loads((self.root / "config" / "model_profiles.json").read_text("utf-8"))
        self.assertEqual(table["rotation"], [{"model": "m-one", "effort": "high"},
                                             {"model": "m-two", "effort": "low"}])
        html, _hidden = self.preview(
            "model_rotation_update", {"rotation": "m-one,high", "project": "demo"},
            expect=400)
        self.assertIn("project_rotation_refused", html)
        self.assertIn("项目级", html)
        html, _hidden = self.preview(
            "model_update", {"role": "worker", "project": "demo", "model": "m",
                             "effort": "high"}, expect=400)
        self.assertIn("worker_not_a_profile", html)

    def test_model_forms_global_project_override_and_clear(self):
        _html, _hidden, result = self.preview_apply(
            "model_update", {"role": "qa", "model": "m-one", "effort": "high"})
        self.assertIn("已写入", result)
        path = self.root / "config" / "model_profiles.json"
        table = json.loads(path.read_text("utf-8"))
        self.assertEqual(table["profiles"]["qa"],
                         {"model": "m-one", "effort": "high"})
        _html, _hidden, result = self.preview_apply(
            "model_update", {"role": "qa", "project": "demo",
                             "model": "m-two", "effort": "low"})
        self.assertIn("已写入", result)
        table = json.loads(path.read_text("utf-8"))
        self.assertEqual(table["projects"]["demo"]["profiles"]["qa"]["model"],
                         "m-two")
        _html, _hidden, result = self.preview_apply(
            "model_project_clear", {"project": "demo", "role": "qa"})
        self.assertIn("已写入", result)
        table = json.loads(path.read_text("utf-8"))
        self.assertEqual(table["projects"]["demo"], {})

    def test_thresholds_form_validates_schema_and_writes(self):
        _html, hidden, result = self.preview_apply(
            "ctx_gate_update", {"refuse": "0.65", "handoff": "0.82"})
        self.assertIn("已写入", result)
        self.assertEqual(self.doc()["ctx_gate"]["thresholds"],
                         {"refuse": 0.65, "handoff": 0.82})
        html, _hidden = self.preview(
            "ctx_gate_update", {"refuse": "0.95", "handoff": "0.8"}, expect=400)
        self.assertIn("invalid_threshold", html)

    def test_credentials_page_masks_and_pending_secret_apply(self):
        html, csrf = self.page_csrf("/config/credentials")
        self.assertIn("project_credential_set", html)
        self.assertIn('type="password"', html)
        status, html, _ = self.form(
            "/config/write/project_credential_set/preview",
            {"csrf": csrf, "project": "demo", "token": SYNTHETIC})
        self.assertEqual(status, 200, html[:300])
        self.assertNotIn(SYNTHETIC, html)
        self.assertIn("****", html)
        self.assertIn("auth/projects/demo.env", html)
        hidden = _hidden(html)
        self.assertNotIn("token", hidden)
        status, result, _ = self.form(
            "/config/write/project_credential_set/apply", hidden)
        self.assertEqual(status, 200, result[:300])
        self.assertNotIn(SYNTHETIC, result)
        path = self.root / "auth" / "projects" / "demo.env"
        self.assertTrue(path.is_file())
        status, html, _ = self.form(
            "/config/write/project_credential_clear/preview",
            {"csrf": csrf, "project": "demo"})
        hidden = _hidden(html)
        status, result, _ = self.form(
            "/config/write/project_credential_clear/apply", hidden)
        self.assertEqual(status, 200, result[:300])
        self.assertFalse(path.exists())


class PlanBinding(_Base):
    def test_tampered_field_is_stale_and_never_writes(self):
        html, hidden = self.preview(
            "project_add", {"name": "acme", "repo": "acme/acme", "cwd": "."})
        hidden["cwd"] = "changed"
        before = (self.root / "allowlist.json").read_bytes()
        status, body, _ = self.form("/config/write/project_add/apply", hidden)
        self.assertEqual(status, 409, body[:300])
        self.assertIn("plan_stale", body)
        self.assertEqual((self.root / "allowlist.json").read_bytes(), before)

    def test_target_byte_change_is_stale_and_package_whitespace_is_not(self):
        html, hidden = self.preview(
            "project_add", {"name": "acme", "repo": "acme/acme", "cwd": "."})
        allow = self.root / "allowlist.json"
        allow.write_bytes(allow.read_bytes() + b"\n")
        before = allow.read_bytes()
        status, body, _ = self.form("/config/write/project_add/apply", hidden)
        self.assertEqual(status, 409, body[:300])
        self.assertIn("plan_stale", body)
        self.assertEqual(allow.read_bytes(), before)
        # package JSON whitespace change does not move the canonical package hash
        pkg_path = self.root / "backups" / "pkg.json"
        pkg_path.parent.mkdir(parents=True, exist_ok=True)
        package = service.export(str(self.root), self.doc(), "config_export", {})
        self.assertTrue(package["ok"], package)
        pkg_path.write_text(json.dumps(json.loads(package["text"]), indent=4) + "\n",
                            encoding="utf-8")
        html, hidden = self.preview("config_import", {"package_path": "backups/pkg.json"})
        self.assertIn("确认写入", html)
        pkg_path.write_text(json.dumps(json.loads(pkg_path.read_text("utf-8")),
                                       indent=1, sort_keys=True), encoding="utf-8")
        status, body, _ = self.form("/config/write/config_import/apply", hidden)
        self.assertEqual(status, 200, body[:300])
        self.assertIn("已写入", body)

    def test_expired_token_and_operation_mismatch_are_stale(self):
        html, hidden = self.preview(
            "project_add", {"name": "acme", "repo": "acme/acme", "cwd": "."})
        hidden2 = dict(hidden)
        status, body, _ = self.form("/config/write/project_update/apply", hidden2)
        self.assertEqual(status, 409, body[:300])
        self.assertIn("plan_stale", body)
        future = time.time() + 100000
        with mock.patch.object(signing.time, "time", return_value=future):
            status, body, _ = self.form("/config/write/project_add/apply", hidden)
        self.assertEqual(status, 409, body[:300])
        self.assertIn("plan_stale", body)

    def test_revision_before_is_raw_file_revision(self):
        allow = self.root / "allowlist.json"
        raw = allow.read_bytes()
        html, _hidden = self.preview("project_update", {"name": "demo", "mode": "assist"})
        raw_rev = hashlib.sha256(raw).hexdigest()[:12]
        self.assertIn(raw_rev, html)
        # hand-edit formatting only -> raw revision changes, preview shows new value
        allow.write_text(json.dumps(json.loads(raw), indent=4) + "\n", encoding="utf-8")
        new_rev = hashlib.sha256(allow.read_bytes()).hexdigest()[:12]
        self.assertNotEqual(new_rev, raw_rev)
        html2, _hidden = self.preview("project_update", {"name": "demo", "mode": "assist"})
        self.assertIn(new_rev, html2)


class UploadDownload(_Base):
    state_dir = "state-custom"

    def _multipart(self, fields: dict, files: list):
        boundary = "----safkc-test-boundary"
        chunks = []
        for key, value in fields.items():
            chunks.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
                f"{value}\r\n".encode("utf-8"))
        for name, filename, data in files:
            chunks.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                f'filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'
                .encode("utf-8") + data + b"\r\n")
        chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
        return b"".join(chunks), f"multipart/form-data; boundary={boundary}"

    def test_upload_config_package_preview_apply_and_cleanup(self):
        _html, csrf = self.page_csrf()
        package = service.export(str(self.root), self.doc(), "config_export", {})
        self.assertTrue(package["ok"], package)
        body = package["text"].encode("utf-8")
        data, ctype = self._multipart({"csrf": csrf, "kind": "config"},
                                      [("file", "package.json", body)])
        status, html, _ = self.req("/config/import/upload", data=data, ctype=ctype)
        self.assertEqual(status, 200, html[:400])
        uid = _hidden(html).get("upload_id")
        self.assertTrue(uid)
        staging = self.root / self.state_dir / "config-import-staging" / uid
        self.assertTrue((staging / "payload.bin").is_file())
        self.assertTrue((staging / "meta.json").is_file())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(staging.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((staging / "payload.bin").stat().st_mode), 0o600)
        html, hidden = self.preview("config_import", {"upload_id": uid})
        self.assertIn("确认写入", html)
        self.assertTrue(hidden.get("upload_id"))
        self.assertNotIn("members", hidden)
        self.assertNotIn('"schema_version": 3', html)
        part = hidden["plan_token"].split(".")[0]
        decoded = json.loads(
            signing.base64.urlsafe_b64decode(
                part + "=" * (-len(part) % 4)).decode("utf-8"))
        self.assertNotIn("files", json.dumps(decoded["plan"]["fields"]))
        self.assertIn("package_hash", decoded["plan"])
        result = self.apply_hidden("config_import", hidden)
        self.assertIn("已写入", result)
        self.assertFalse(staging.exists(), "apply 成功后暂存未清理")

    def test_upload_validation_limits_and_failures(self):
        _html, csrf = self.page_csrf()
        data, ctype = self._multipart({"csrf": csrf, "kind": "config"},
                                      [("file", "bad.json", b"not json")])
        status, body, _ = self.req("/config/import/upload", data=data, ctype=ctype)
        self.assertEqual(status, 400, body[:200])
        files = [("file", f"f{i}.json", b"{}") for i in range(5)]
        data, ctype = self._multipart({"csrf": csrf, "kind": "config"}, files)
        status, body, _ = self.req("/config/import/upload", data=data, ctype=ctype)
        self.assertEqual(status, 413, body[:200])
        with mock.patch.object(transfer, "MAX_FILE_BYTES", 8):
            data, ctype = self._multipart(
                {"csrf": csrf, "kind": "config"},
                [("file", "big.json", b'{"a":1234567890}')])
            status, body, _ = self.req("/config/import/upload", data=data, ctype=ctype)
        self.assertEqual(status, 413, body[:200])
        status, body, _ = self.req(
            "/config/import/upload", data=data, ctype="multipart/form-data; boundary=x")
        self.assertIn(status, (400, 403, 413))

    def test_stale_staging_cleanup_only_touches_controlled_members(self):
        doc = self.doc()
        old = time.time() - 25 * 3600
        meta, problem = transfer.stage_upload(
            self.root, doc, "config", "old.json",
            json.dumps({"schema_version": 2, "files": {}}).encode(), now=old)
        self.assertTrue(meta, problem)
        staging = transfer.staging_root(self.root, doc)
        outside = self.root / "backups" / "keep.json"
        _json(outside, {"keep": True})
        stray = staging / "keep-me.txt"
        stray.write_text("x", encoding="utf-8")
        removed = transfer.cleanup_stale(self.root, doc)
        self.assertIn(meta["upload_id"], removed)
        self.assertFalse((staging / meta["upload_id"]).exists())
        self.assertTrue(outside.is_file())
        self.assertTrue(stray.exists(), "清理越界删除了未登记文件")

    def test_startup_cleanup_uses_resolved_state_dir(self):
        doc = self.doc()
        old = time.time() - 25 * 3600
        meta, problem = transfer.stage_upload(
            self.root, doc, "config", "old.json",
            json.dumps({"schema_version": 2, "files": {}}).encode(), now=old)
        self.assertTrue(meta, problem)
        staging = transfer.staging_root(self.root, doc)
        self.assertTrue((staging / meta["upload_id"]).exists())
        second, _token = serve.make_server(
            token="tok-startup", inspect=lambda: view.inspect(self.root),
            config=(str(self.root), ""))
        try:
            self.assertFalse((staging / meta["upload_id"]).exists())
        finally:
            second.server_close()

    def test_disk_package_allowlist_and_arbitrary_path_refusal(self):
        package = service.export(str(self.root), self.doc(), "config_export", {})
        _json(self.root / "backups" / "pkg.json", json.loads(package["text"]))
        html, hidden = self.preview("config_import", {"package_path": "backups/pkg.json"})
        self.assertIn("确认写入", html)
        outside = self.base / "outside.json"
        _json(outside, {"files": {}})
        for bad in (str(outside), "../../outside.json", "/etc/passwd"):
            html, _hidden = self.preview("config_import", {"package_path": bad},
                                         expect=400)
            self.assertIn("import roots", html)
            self.assertNotIn("root:", html)

    def test_export_downloads_and_sensitive_post_rules(self):
        _html, csrf = self.page_csrf()
        status, code, headers = self.form("/config/export/config_export", {"csrf": csrf})
        self.assertEqual(status, 200)
        self.assertIn('attachment; filename="safkc-config-package.json"',
                      headers.get("Content-Disposition", ""))
        self.assertEqual(json.loads(code)["schema_version"], 3)
        status, code, headers = self.req("/config/export/config_export",
                                         token=self.token, raw=True)
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        status, body, _ = self.req(
            "/config/export/config_export?include_sensitive=1", token=self.token)
        self.assertEqual(status, 405, body[:200])
        (self.root / "auth").mkdir(exist_ok=True)
        (self.root / "auth" / "github.env").write_text(
            "GITHUB_TOKEN=synthetic\n", encoding="utf-8")
        status, body, _ = self.form("/config/export/config_export",
                                    {"csrf": csrf, "include_sensitive": "true"})
        self.assertEqual(status, 400, body[:200])
        self.assertIn("confirm_required", body)
        status, code, headers = self.form(
            "/config/export/config_export",
            {"csrf": csrf, "include_sensitive": "true", "confirm": "true"})
        self.assertEqual(status, 200)
        self.assertIn("safkc-config-package-sensitive.json",
                      headers.get("Content-Disposition", ""))
        self.assertIn("auth", json.loads(code))
        status, body, _ = self.form(
            "/config/export/config_export", {"include_sensitive": "true",
                                              "confirm": "true"})
        self.assertEqual(status, 403, body[:200])

    def test_ledger_and_rules_imports_match_their_shapes(self):
        _html, csrf = self.page_csrf()
        ledger = self.root / self.state_dir / "ledger.jsonl"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text('{"t":"2026-01-01","who":"a","act":"x","out":"ok","repo":"owner/demo"}\n',
                          encoding="utf-8")
        # wrong shape (files) is refused; text+repo works
        status, html, _ = self.form(
            "/config/write/ledger_import/preview",
            {"csrf": csrf, "files": "{}"})
        self.assertEqual(status, 400, html[:200])
        html, hidden = self.preview(
            "ledger_import", {"repo": "owner/demo",
                              "text": '{"t":"2026-02-01","who":"b","act":"y","out":"ok","repo":"owner/demo"}\n'})
        result = self.apply_hidden("ledger_import", hidden)
        self.assertIn("已写入", result)
        self.assertIn("2026-02-01", ledger.read_text("utf-8"))
        html, _hidden = self.preview(
            "rules_import", {"rules": '{"repo":{"worker.md":"# worker\\n"}}'},
            expect=400)
        self.assertIn("repo_root", html)
        layer = self.root / "rules-layer"
        layer.mkdir()
        agent = self.doc()
        agent["charter"] = {"repo_root": str(layer)}
        _json(self.root / "config" / "agent.json", agent)
        html, hidden = self.preview(
            "rules_import", {"rules": '{"repo":{"worker.md":"# worker\\n"}}'})
        result = self.apply_hidden("rules_import", hidden)
        self.assertIn("已写入", result)
        self.assertEqual((layer / "worker.md").read_text("utf-8"), "# worker\n")


class MaintenanceLock(_Base):
    state_dir = "state-lock"

    def test_config_preview_apply_and_credentials_blocked_by_lock(self):
        state = self.root / self.state_dir
        with maintenance.maintenance_lock(state, job_id="job-lock",
                                          purpose="migration"):
            html, csrf = self.page_csrf()
            html, _hidden = self.preview(
                "project_add", {"name": "acme", "repo": "acme/acme"}, expect=409)
            self.assertIn("maintenance_busy", html)
            status, body, _ = self.form(
                "/config/write/project_credential_set/preview",
                {"csrf": csrf, "project": "demo", "token": SYNTHETIC})
            self.assertEqual(status, 409, body[:300])
            self.assertIn("maintenance_busy", body)
            self.assertEqual(
                service.preview(str(self.root), self.doc(), "project_add",
                                {"name": "acme", "repo": "acme/acme"})["code"],
                "maintenance_busy")
        html, hidden = self.preview(
            "project_add", {"name": "acme", "repo": "acme/acme", "cwd": "."})
        self.assertIn("确认写入", html)

    def test_lock_record_fields_and_stale_takeover(self):
        state = self.root / self.state_dir
        with maintenance.maintenance_lock(state, job_id="job-1", purpose="migration"):
            info = json.loads(maintenance.lock_path(state).read_text("utf-8"))
            for key in ("job_id", "pid", "purpose", "acquired_at", "cmdline_hash"):
                self.assertIn(key, info)
            self.assertEqual(info["job_id"], "job-1")
            self.assertEqual(info["pid"], os.getpid())
            self.assertIn("maintenance_busy", maintenance.lock_problem(state))
        self.assertEqual(maintenance.lock_problem(state), "")
        maintenance.lock_path(state).write_text(
            json.dumps({"job_id": "dead", "pid": 999999, "cmdline_hash": "x"}),
            encoding="utf-8")
        self.assertIn("dead", maintenance.inspect_lock(maintenance.lock_path(state))["info"].get("job_id", ""))
        self.assertEqual(maintenance.lock_problem(state), "")
        with maintenance.maintenance_lock(state, job_id="new"):
            self.assertTrue(maintenance.lock_path(state).exists())
        maintenance.lock_path(state).write_text("{broken", encoding="utf-8")
        self.assertIn("maintenance_busy", maintenance.lock_problem(state))

    def test_target_path_lock_is_normalized_and_does_not_create_target(self):
        target = self.base / "fresh-target"
        with maintenance.target_locks(target, job_id="job-a"):
            lock = maintenance.target_lock_path(target)
            self.assertEqual(lock.parent, self.base.resolve())
            self.assertTrue(lock.is_file())
            self.assertFalse(target.exists(), "干净 target 不应被创建")
            with self.assertRaises(maintenance.LockBusy):
                with maintenance.target_locks(str(target), job_id="job-b"):
                    pass
            alt = Path(str(target).upper()) if os.name == "nt" else target
            self.assertEqual(maintenance.target_lock_path(alt), lock)
        self.assertFalse(lock.exists())

    def test_existing_target_holds_path_and_maintenance_lock(self):
        target = self.base / "runtime-target"
        workbench_service.init(str(target))
        _json(target / "config" / "agent.json", AGENT)
        with maintenance.target_locks(target, job_id="job-x"):
            self.assertTrue(maintenance.target_lock_path(target).is_file())
            runtime = maintenance.target_runtime_root(target)
            self.assertTrue(maintenance.lock_path(runtime).is_file())
            self.assertIn("maintenance_busy", maintenance.lock_problem(runtime))
        self.assertFalse(maintenance.target_lock_path(target).exists())

    def test_target_parent_and_allowed_destinations_are_checked(self):
        missing = self.base / "no-parent" / "target"
        with self.assertRaises(ValueError):
            with maintenance.target_locks(missing, job_id="job"):
                pass
        allowed = self.base / "allowed"
        allowed.mkdir()
        outside = self.base / "outside-target"
        with self.assertRaises(ValueError):
            with maintenance.target_locks(outside, job_id="job",
                                          allowed_roots=[allowed]):
                pass
        with maintenance.target_locks(allowed / "new", job_id="job",
                                      allowed_roots=[allowed]):
            self.assertTrue(maintenance.target_lock_path(allowed / "new").is_file())

    def test_migration_apply_reports_busy_and_target_unusable(self):
        from super_agent import workbench_migration_apply as mapply

        target = self.base / "mig-target"
        target.mkdir()
        with maintenance.target_locks(target, job_id="held"):
            out = mapply.apply({"package": str(self.base / "pkg"),
                                "target": str(target), "digest": "x"})
            self.assertFalse(out["ok"])
            self.assertEqual(out["code"], "maintenance_busy")
        out = mapply.apply({"package": str(self.base / "pkg"),
                            "target": str(self.base / "no-parent" / "t"),
                            "digest": "x"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "target_unusable")


if __name__ == "__main__":
    unittest.main()
