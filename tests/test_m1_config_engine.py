"""engine source, display_tz, external writes and N-05.

Every case uses a temporary workbench and synthetic documents; no credential or
real deployment is touched.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import (
    agent_config,
    config,
    workbench_config_display as display_ops,
    workbench_config_service as service,
    workbench_config_write as writer,
    workbench_engine_config as engine_mod,
    workbench_external_proof as proof,
    workbench_service,
    workbench_ui_auth,
    workbench_ui_config_page as page_mod,
    workbench_ui_config_view as cv,
    workbench_ui_legacy as legacy_mod,
    workbench_ui_view as view_mod,
)

AGENT = {"schema_version": 1, "paths": {"state_dir": "data"}}
ALLOWLIST = {"schema_version": 1, "projects": {}}


def _json(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8")
    return path


def _contains_path(value, needle: str) -> bool:
    if isinstance(value, str):
        return needle in value
    if isinstance(value, dict):
        return any(_contains_path(k, needle) or _contains_path(v, needle)
                   for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_contains_path(item, needle) for item in value)
    return False


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.root = self.base / "wb"
        for name in ("config", "data", "handoff", "backups", "auth"):
            (self.root / name).mkdir(parents=True)
        self.agent_path = _json(self.root / "config" / "agent.json", AGENT)
        self.engine_path = _json(self.root / "engine.json", {})
        _json(self.root / "allowlist.json", ALLOWLIST)
        self._saved = os.environ.get(agent_config.ENV_FILE)
        os.environ[agent_config.ENV_FILE] = str(self.agent_path)
        agent_config._reset_cache()

    def tearDown(self):
        if self._saved is None:
            os.environ.pop(agent_config.ENV_FILE, None)
        else:
            os.environ[agent_config.ENV_FILE] = self._saved
        agent_config._reset_cache()
        self._tmp.cleanup()

    def agent_doc(self) -> dict:
        return json.loads(self.agent_path.read_text(encoding="utf-8"))

    def engine_doc(self) -> dict:
        return json.loads(self.engine_path.read_text(encoding="utf-8"))

    def ctx(self, explicit=None) -> dict:
        insp = workbench_service.inspect(str(self.root), env={},
                                         engine_config=explicit)
        return insp["evidence"]["engine_config"]

    def preview(self, operation, body, *, engine=None):
        return service.preview(str(self.root), self.agent_doc(), operation,
                               body, engine=engine)

    def apply(self, operation, body, *, engine=None):
        return service.apply(str(self.root), self.agent_doc(), operation,
                             {**body, "confirm": True}, engine=engine)


class DisplayTzTest(_Base):
    def test_preview_shows_old_new_and_agent_dead_key(self):
        _json(self.engine_path, {"display_tz": "Asia/Shanghai"})
        _json(self.agent_path, {**AGENT, "display_tz": "Asia/Shanghai"})
        before_engine = self.engine_path.read_bytes()
        before_agent = self.agent_path.read_bytes()
        out = self.preview("display_tz_update", {"display_tz": "UTC"})
        self.assertTrue(out["ok"], out)
        ev = out["evidence"]
        self.assertEqual(ev["old_value"], "Asia/Shanghai")
        self.assertEqual(ev["old_engine_value"], "Asia/Shanghai")
        self.assertEqual(ev["new_value"], "UTC")
        self.assertEqual(ev["new_engine_value"], "UTC")
        self.assertEqual(ev["agent_dead_key"]["key"], "display_tz")
        self.assertEqual(ev["agent_dead_key"]["value"], "Asia/Shanghai")
        self.assertEqual([item["rel"] for item in ev["extra_files"]],
                         ["config/agent.json"])
        self.assertTrue(any("移除" in line for line in out["warnings"]))
        self.assertEqual(self.engine_path.read_bytes(), before_engine)
        self.assertEqual(self.agent_path.read_bytes(), before_agent)

    def test_apply_writes_engine_effective_utc_and_removes_dead_key(self):
        _json(self.engine_path, {"display_tz": "Asia/Shanghai"})
        _json(self.agent_path, {**AGENT, "display_tz": "Asia/Shanghai"})
        out = self.apply("display_tz_update", {"display_tz": "UTC"})
        self.assertTrue(out["ok"], out)
        self.assertEqual(self.engine_doc()["display_tz"], "UTC")
        self.assertNotIn("display_tz", self.agent_doc())
        self.assertEqual(out["evidence"]["saved_value"], "UTC")
        self.assertEqual(out["evidence"]["effective_value"], "UTC")
        self.assertTrue(out["evidence"]["restart_required"])
        self.assertIn("restart_state", out["evidence"])
        agent_config._reset_cache()
        cfg = config.load(str(self.engine_path), agent_config.overrides())
        self.assertEqual(cfg["display_tz"], "UTC")
        self.assertTrue(any("重启" in line for line in out["warnings"]))

    def test_multi_file_apply_failure_rolls_back_both_files(self):
        _json(self.engine_path, {"display_tz": "Asia/Shanghai"})
        _json(self.agent_path, {**AGENT, "display_tz": "Asia/Shanghai"})
        before_engine = self.engine_path.read_bytes()
        before_agent = self.agent_path.read_bytes()
        original = writer.Journal.write
        calls = {"n": 0}

        def flaky(journal, payload):
            calls["n"] += 1
            if calls["n"] == 2:
                raise writer.WriteError("注入第二文件写入失败")
            return original(journal, payload)

        with mock.patch.object(writer.Journal, "write", flaky):
            out = self.apply("display_tz_update", {"display_tz": "UTC"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "write_failed")
        self.assertEqual(self.engine_path.read_bytes(), before_engine)
        self.assertEqual(self.agent_path.read_bytes(), before_agent)

    def test_browser_cannot_submit_a_path(self):
        out = self.preview("display_tz_update", {
            "display_tz": "UTC", "engine_path": str(self.base / "evil.json")})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "path_not_allowed")
        self.assertFalse((self.base / "evil.json").exists())

    def test_missing_parent_or_unwritable_parent_is_refused_with_cli_hint(self):
        _json(self.engine_path, {"display_tz": "Asia/Shanghai"})
        with mock.patch("super_agent.workbench_config_display.os.access",
                        return_value=False):
            out = self.preview("display_tz_update", {"display_tz": "UTC"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "engine_target_unusable")
        self.assertTrue(any("workbench_config_display" in e for e in out["errors"]))
        self.assertEqual(self.engine_doc()["display_tz"], "Asia/Shanghai")


class EngineSourceAndPortsTest(_Base):
    def test_inspect_reports_default_and_explicit_sources(self):
        _json(self.engine_path, {"display_tz": "UTC"})
        default = workbench_service.inspect(str(self.root), env={})
        ev = default["evidence"]["engine_config"]
        self.assertEqual(ev["path"], "engine")
        self.assertEqual(ev["source"], "default")
        self.assertEqual(ev["document"]["display_tz"], "UTC")
        custom = _json(self.root / "custom-engine.json", {"role": "x"})
        inside = workbench_service.inspect(str(self.root), env={},
                                           engine_config=str(custom))
        self.assertEqual(inside["evidence"]["engine_config"]["path"],
                         "custom-engine.json")
        self.assertEqual(inside["evidence"]["engine_config"]["source"], "argument")
        ext = _json(self.base / "ext" / "engine-real.json", {"role": "y"})
        outside = workbench_service.inspect(str(self.root), env={},
                                            engine_config=str(ext))
        self.assertEqual(outside["evidence"]["engine_config"]["path"],
                         "external:engine")
        public = view_mod.inspect_json(outside)
        self.assertFalse(_contains_path(public, str(ext.parent)),
                         "inspect.json 泄露了外部绝对路径")

    def test_launcher_leg_injects_the_startup_config_path(self):
        import asyncio
        from types import SimpleNamespace

        from super_agent import workbench_ui_serve as serve_mod
        from super_agent.launcher_parts import workbench_leg

        ext = _json(self.base / "ext" / "startup.json", {"role": "x"})
        captured = {}

        class Dummy:
            server_address = ("127.0.0.1", 0)

            def serve_forever(self):
                pass

            def shutdown(self):
                pass

            def server_close(self):
                pass

        def fake_make_server(**kwargs):
            captured.update(kwargs)
            return Dummy(), "tok"

        store = SimpleNamespace(root=self.root / "data",
                                log_event=lambda *a, **k: None)
        with mock.patch.dict(os.environ, {"SAFKC_WORKBENCH": str(self.root)}),                 mock.patch.object(serve_mod, "make_server", fake_make_server):
            asyncio.run(workbench_leg.serve("127.0.0.1", 58733, store,
                                            engine_config=str(ext)))
            ev = captured["inspect"]()["evidence"]["engine_config"]
        self.assertEqual(ev["path"], "external:engine")
        self.assertEqual(ev["source"], "argument")

    def test_ports_use_engine_raw_doc_and_merged_effective_values(self):
        _json(self.engine_path, {"bus": {"port": 58901},
                                 "engine": {"at_question_port": 58741},
                                 "readapi": {"port": 58742},
                                 "workbench_ui": {"port": 58999}})
        insp = workbench_service.inspect(str(self.root), env={})
        data = page_mod.view(insp)
        rows = {row["name"]: row for row in data["ports"]}
        for name, value in (("wss_bus", 58901), ("decide_watch", 58741),
                            ("readapi", 58742), ("workbench_ui", 58999)):
            self.assertEqual(rows[name]["value"], value)
            self.assertTrue(rows[name]["declared"])
        _json(self.engine_path, {})
        data = page_mod.view(workbench_service.inspect(str(self.root), env={}))
        rows = {row["name"]: row for row in data["ports"]}
        self.assertEqual(rows["wss_bus"]["value"], 58800)
        self.assertFalse(rows["wss_bus"]["declared"])

    def test_listening_is_only_a_local_tcp_connection(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        try:
            rows = {row["name"]: row for row in cv.ports(
                {"workbench_ui": {"port": port}})}
            self.assertTrue(rows["workbench_ui"]["listening"])
        finally:
            sock.close()


class ExternalEngineWriteTest(_Base):
    def setUp(self):
        super().setUp()
        self.ext_dir = self.base / "ext-checkout"
        self.ext_dir.mkdir()
        self.ext_file = _json(self.ext_dir / "engine.json",
                              {"display_tz": "Asia/Shanghai"})
        self.ext_ctx = self.ctx(str(self.ext_file))

    def test_external_preview_and_apply_are_safe_and_redacted(self):
        before = self.ext_file.read_bytes()
        meta_before = proof.snapshot(self.ext_file)
        seen_roots = []
        original_rglob = Path.rglob

        def watched_rglob(path, *args, **kwargs):
            seen_roots.append(path.resolve())
            return original_rglob(path, *args, **kwargs)

        with mock.patch.object(Path, "rglob", watched_rglob):
            preview = self.preview("display_tz_update",
                                   {"display_tz": "UTC"}, engine=self.ext_ctx)
        self.assertTrue(preview["ok"], preview)
        self.assertEqual(preview["evidence"]["target"], "external:engine")
        self.assertEqual(preview["evidence"]["path"], "external:engine")
        self.assertFalse(_contains_path(preview, str(self.ext_dir)))
        self.assertEqual(self.ext_file.read_bytes(), before)
        self.assertEqual(proof.snapshot(self.ext_file), meta_before)
        self.assertTrue(seen_roots)
        self.assertTrue(all(r == self.root.resolve() for r in seen_roots),
                        f"preview 遍历了工作台根之外的目录：{seen_roots}")
        self.assertEqual(set(meta_before["target"]),
                         {"exists", "mtime_ns", "size", "st_ino"})
        _json(self.agent_path, {**AGENT, "display_tz": "Asia/Shanghai"})
        out = self.apply("display_tz_update", {"display_tz": "UTC"},
                         engine=self.ext_ctx)
        self.assertTrue(out["ok"], out)
        self.assertFalse(_contains_path(out, str(self.ext_dir)))
        self.assertEqual(json.loads(self.ext_file.read_text("utf-8"))
                         ["display_tz"], "UTC")
        snapshots = list((self.root / "backups").glob("config-*"))
        self.assertTrue(snapshots)
        copies = list(self.root.joinpath("backups").rglob("engine.json"))
        self.assertTrue(any(p.read_bytes() == before for p in copies))

    def test_snapshot_failure_leaves_zero_changes_and_gives_cli_hint(self):
        before = self.ext_file.read_bytes()
        meta_before = proof.snapshot(self.ext_file)
        with mock.patch.object(writer.Journal, "snapshot",
                               side_effect=writer.WriteError("注入快照失败")):
            out = self.apply("display_tz_update", {"display_tz": "UTC"},
                             engine=self.ext_ctx)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "write_failed")
        self.assertEqual(self.ext_file.read_bytes(), before)
        self.assertEqual(proof.snapshot(self.ext_file), meta_before)
        self.assertTrue(any("workbench_config_display" in line
                            for line in out["errors"]), out["errors"])
        self.assertFalse(_contains_path(out, str(self.ext_dir)))

    def test_unregistered_or_missing_target_is_refused(self):
        missing = self.base / "no-such-parent" / "engine.json"
        ctx = self.ctx(str(missing))
        out = self.preview("display_tz_update", {"display_tz": "UTC"},
                           engine=ctx)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "engine_target_unusable")
        self.assertFalse(missing.exists())


class LegacyUiKeysTest(_Base):
    def _seed_engine(self, **ui):
        _json(self.engine_path, {"workbench_ui": ui,
                                 "bus": {"port": 58800}})

    def test_current_release_accepts_and_warns_per_key(self):
        self._seed_engine(session_days=99, max_failures=9,
                          lockout_minutes=90)
        _json(self.root / "config" / "workbench_ui.json", {
            "schema_version": 1,
            "workbench_ui": {"session_days": 7, "max_failures": 3,
                             "lockout_minutes": 20}})
        insp = workbench_service.inspect(str(self.root), env={})
        self.assertTrue(insp["ok"], insp)
        joined = "\n".join(insp["warnings"])
        for key in ("session_days", "max_failures", "lockout_minutes"):
            self.assertIn(f"legacy_ui_engine_key: workbench_ui.{key}", joined)
        self.assertIn(legacy_mod.TARGET, joined)
        from super_agent import bootstrap_check
        row = bootstrap_check.check_legacy_ui_keys(self.root)
        self.assertEqual(row["level"], "warn")
        self.assertIn("session_days", row["detail"])
        self.assertIn(legacy_mod.TARGET, row["detail"])
        settings = workbench_ui_auth.settings(self.root)
        self.assertEqual(settings["session_days"], 7)
        page = page_mod.view(insp)
        self.assertTrue(any("legacy_ui_engine_key" in line
                            for line in page["warnings"]))
        html = page_mod.render(page)
        self.assertIn("不生效", html)
        self.assertIn(legacy_mod.TARGET, html)

    def test_migration_conflict_shows_diff_and_does_not_overwrite(self):
        self._seed_engine(session_days=99, max_failures=9,
                          lockout_minutes=90)
        ui_path = _json(self.root / "config" / "workbench_ui.json", {
            "schema_version": 1,
            "workbench_ui": {"session_days": 7, "max_failures": 9,
                             "lockout_minutes": 90}})
        before_ui = ui_path.read_bytes()
        before_engine = self.engine_path.read_bytes()
        out = self.preview("legacy_ui_keys_migrate", {})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "legacy_ui_conflict")
        self.assertEqual(out["evidence"]["conflicts"][0]["key"], "session_days")
        self.assertTrue(out["evidence"]["conflicts"][0]["engine"] == 99)
        self.assertTrue(out["evidence"]["conflicts"][0]["ui"] == 7)
        self.assertTrue(any(row["path"] == "workbench_ui.session_days"
                            for row in out["evidence"]["proposed_diff"]))
        refused = self.apply("legacy_ui_keys_migrate", {})
        self.assertFalse(refused["ok"])
        self.assertEqual(ui_path.read_bytes(), before_ui)
        self.assertEqual(self.engine_path.read_bytes(), before_engine)

    def test_migration_apply_writes_ui_and_removes_engine_keys(self):
        self._seed_engine(session_days=99, max_failures=9,
                          lockout_minutes=90)
        ui_path = _json(self.root / "config" / "workbench_ui.json", {
            "schema_version": 1,
            "workbench_ui": {"password_hash": "pbkdf2$synthetic"}})
        before_hash = json.loads(ui_path.read_text("utf-8"))["workbench_ui"][
            "password_hash"]
        out = self.apply("legacy_ui_keys_migrate", {})
        self.assertTrue(out["ok"], out)
        ui_doc = json.loads(ui_path.read_text(encoding="utf-8"))
        self.assertEqual(ui_doc["workbench_ui"]["session_days"], 99)
        self.assertEqual(ui_doc["workbench_ui"]["max_failures"], 9)
        self.assertEqual(ui_doc["workbench_ui"]["lockout_minutes"], 90)
        self.assertEqual(ui_doc["workbench_ui"]["password_hash"], before_hash)
        engine_doc = self.engine_doc()
        for key in legacy_mod.UI_KEYS:
            self.assertNotIn(key, engine_doc.get("workbench_ui") or {})
        settings = workbench_ui_auth.settings(self.root)
        self.assertEqual(settings["session_days"], 99)
        self.assertIn("config/workbench_ui.json", out["evidence"]["written"])
        self.assertIn("engine", out["evidence"]["written"])
        self.assertIn("pbkdf2$synthetic", ui_path.read_text("utf-8"))
        self.assertNotIn("pbkdf2$synthetic",
                         json.dumps(out, ensure_ascii=False))

    def test_migration_failure_rolls_back_both_files(self):
        self._seed_engine(session_days=99)
        ui_path = _json(self.root / "config" / "workbench_ui.json", {
            "schema_version": 1, "workbench_ui": {}})
        before_ui = ui_path.read_bytes()
        before_engine = self.engine_path.read_bytes()
        original = writer.Journal.write
        calls = {"n": 0}

        def flaky(journal, payload):
            calls["n"] += 1
            if calls["n"] == 2:
                raise writer.WriteError("注入第二文件写入失败")
            return original(journal, payload)

        with mock.patch.object(writer.Journal, "write", flaky):
            out = self.apply("legacy_ui_keys_migrate", {})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "write_failed")
        self.assertEqual(ui_path.read_bytes(), before_ui)
        self.assertEqual(self.engine_path.read_bytes(), before_engine)

    def test_migration_with_external_engine_redacts_absolute_path(self):
        ext_dir = self.base / "ext-wb"
        ext_dir.mkdir()
        ext_file = _json(ext_dir / "engine.json", {
            "workbench_ui": {"session_days": 99, "max_failures": 9,
                             "lockout_minutes": 90}})
        ui_path = _json(self.root / "config" / "workbench_ui.json", {
            "schema_version": 1, "workbench_ui": {}})
        ctx = self.ctx(str(ext_file))
        preview = service.preview(str(self.root), self.agent_doc(),
                                  "legacy_ui_keys_migrate", {}, engine=ctx)
        self.assertTrue(preview["ok"], preview)
        self.assertFalse(_contains_path(preview, str(ext_dir)))
        out = service.apply(str(self.root), self.agent_doc(),
                            "legacy_ui_keys_migrate", {"confirm": True},
                            engine=ctx)
        self.assertTrue(out["ok"], out)
        self.assertFalse(_contains_path(out, str(ext_dir)))
        self.assertEqual(json.loads(ext_file.read_text("utf-8")), {})
        self.assertEqual(json.loads(ui_path.read_text("utf-8"))
                         ["workbench_ui"]["session_days"], 99)
        self.assertIn("external:engine", out["evidence"]["written"])

    def test_cli_preview_and_apply(self):
        self._seed_engine(session_days=99, max_failures=9,
                          lockout_minutes=90)
        ui_path = _json(self.root / "config" / "workbench_ui.json", {
            "schema_version": 1, "workbench_ui": {}})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = legacy_mod.main(["preview", "--root", str(self.root),
                                  "--json"])
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertEqual(json.loads(ui_path.read_text("utf-8")),
                         {"schema_version": 1, "workbench_ui": {}})
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = legacy_mod.main(["apply", "--root", str(self.root),
                                  "--confirm", "--json"])
        self.assertEqual(rc, 0, buf.getvalue())
        body = json.loads(buf.getvalue())
        self.assertTrue(body["ok"])
        self.assertEqual(json.loads(ui_path.read_text("utf-8"))
                         ["workbench_ui"]["session_days"], 99)
        self.assertNotIn("session_days", self.engine_doc()
                         .get("workbench_ui") or {})


if __name__ == "__main__":
    unittest.main()
