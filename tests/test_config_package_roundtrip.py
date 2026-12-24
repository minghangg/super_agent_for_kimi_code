"""Schema-v3 config package roundtrip, CLI, size budgets and sensitive UI rules."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from super_agent import (
    workbench_config_package as pkg_mod,
    workbench_config_service as service,
    workbench_service,
    workbench_ui_serve as serve,
    workbench_ui_view as view,
)

ROOT = Path(__file__).resolve().parent.parent
ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "issues": [1, 2],
                 "actions": ["collect", "reconcile"], "roles": ["worker", "qa"]},
    },
}
UI_DOC = {"schema_version": 1, "workbench_ui": {
    "password_hash": "pbkdf2_sha256$synthetic", "session_days": 12,
    "max_failures": 4, "lockout_minutes": 25, "leftover_days": 9}}


def _json(path: Path, doc) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def _contains(value, needle: str) -> bool:
    if isinstance(value, str):
        return needle in value
    if isinstance(value, dict):
        return any(_contains(k, needle) or _contains(v, needle)
                   for k, v in value.items())
    if isinstance(value, list):
        return any(_contains(item, needle) for item in value)
    return False


def _tree(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.src = self.base / "src"
        self.dst = self.base / "dst"
        workbench_service.init(str(self.src))
        workbench_service.init(str(self.dst))
        _json(self.src / "allowlist.json", ALLOWLIST)

    def tearDown(self):
        self._tmp.cleanup()

    def agent(self, root: Path) -> dict:
        return json.loads((root / "config" / "agent.json").read_text("utf-8"))

    def export(self, *, root=None, body=None) -> dict:
        root = root or self.src
        out = service.export(str(root), self.agent(root), "config_export",
                             body or {})
        self.assertTrue(out["ok"], out)
        return json.loads(out["text"])

    def cli(self, *args, expect=0) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        proc = subprocess.run(
            [sys.executable, "-m", "super_agent.workbench_config_cli", *args],
            cwd=str(ROOT), env=env, capture_output=True, text=True)
        if expect is not None:
            self.assertEqual(proc.returncode, expect,
                             proc.stdout + proc.stderr)
        return proc

    def write_package(self, package: dict, name="package.json") -> Path:
        path = self.base / name
        path.write_text(json.dumps(package, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
        return path


class RoundtripAndCli(_Base):
    def test_v3_roundtrip_manifest_and_apply(self):
        package = self.export()
        self.assertEqual(package["schema_version"], 3)
        self.assertEqual(package["package_kind"], "config")
        self.assertFalse(package["include_sensitive"])
        self.assertIsInstance(package["members"], list)
        for member in package["members"]:
            for field in ("kind", "source_binding", "target_binding",
                          "sensitive", "sha256", "bytes"):
                self.assertIn(field, member)
        allow_member = next(m for m in package["members"]
                            if m["kind"] == "allowlist")
        raw = pkg_mod.canonical_bytes(package["files"][allow_member["payload_key"]])
        self.assertEqual(allow_member["sha256"], hashlib.sha256(raw).hexdigest())
        pre = service.preview(str(self.dst), self.agent(self.dst),
                              "config_import", package)
        self.assertTrue(pre["ok"], pre)
        out = service.apply(str(self.dst), self.agent(self.dst),
                            "config_import", {**package, "confirm": True})
        self.assertTrue(out["ok"], out)
        written = json.loads(
            (self.dst / "allowlist.json").read_text("utf-8"))
        self.assertEqual(written["projects"]["demo"]["issues"], [1, 2])

    def test_cli_export_preview_apply_and_readme_commands(self):
        package_path = self.base / "pkg.json"
        proc = self.cli("export", "--root", str(self.src), "--out",
                        str(package_path))
        summary = json.loads(proc.stdout)
        self.assertEqual(set(summary), {"path", "count", "sensitive"})
        self.assertTrue(package_path.is_file())
        package = json.loads(package_path.read_text("utf-8"))
        self.assertEqual(package["schema_version"], 3)
        before = _tree(self.dst)
        proc = self.cli("preview", "--root", str(self.dst), "--package",
                        str(package_path))
        preview = json.loads(proc.stdout)
        self.assertTrue(preview["ok"], preview)
        plan_hash = preview["plan_hash"]
        self.assertTrue(plan_hash)
        self.assertEqual(_tree(self.dst), before, "preview 写了文件")
        proc = self.cli("preview", "--root", str(self.dst), "--package",
                        str(package_path))
        self.assertEqual(json.loads(proc.stdout)["plan_hash"], plan_hash,
                         "相同输入 plan_hash 必须确定")
        out = json.loads(self.cli(
            "apply", "--root", str(self.dst), "--package",
            str(package_path), "--plan-hash", plan_hash, "--confirm").stdout)
        self.assertTrue(out["ok"], out)
        self.assertIn("demo", json.loads(
            (self.dst / "allowlist.json").read_text("utf-8"))["projects"])
        # literal commands from package README (substituting placeholders)
        readme = package["readme"]
        cmd_lines = []
        lines = readme.splitlines()
        index = 0
        while index < len(lines):
            line = lines[index].strip()
            if line.startswith("python -m super_agent.workbench_config_cli"):
                command = line
                while command.endswith("\\"):
                    index += 1
                    command = command[:-1] + " " + lines[index].strip()
                cmd_lines.append(command)
            index += 1
        self.assertTrue(cmd_lines)
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        readme_cmds = {}
        for line in cmd_lines:
            args = shlex.split(line.replace("\\", ""))
            for word in ("preview", "apply"):
                if word in args:
                    readme_cmds[word] = args
        self.assertIn("preview", readme_cmds)
        args = [arg.replace("<root>", str(self.dst)).replace(
            "<package.json>", str(package_path)) for arg in readme_cmds["preview"]]
        proc = subprocess.run([sys.executable if args[0] == "python" else args[0],
                               *args[1:]], cwd=str(ROOT), env=env,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("plan_hash", proc.stdout)
        self.assertIn("apply", readme_cmds)
        readme_hash = json.loads(proc.stdout)["plan_hash"]
        args = [arg.replace("<root>", str(self.dst)).replace(
            "<package.json>", str(package_path)).replace(
            "<plan_hash>", readme_hash) for arg in readme_cmds["apply"]]
        proc = subprocess.run([sys.executable if args[0] == "python" else args[0],
                               *args[1:]], cwd=str(ROOT), env=env,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["ok"])
        # old invalid README command is gone and that module fails non-zero
        self.assertNotIn("workbench_config_service", readme)
        old = subprocess.run(
            [sys.executable, "-m", "super_agent.workbench_config_service",
             "--import", "missing.json"], cwd=str(ROOT), env=env,
            capture_output=True, text=True)
        self.assertNotEqual(old.returncode, 0)

    def test_cli_plan_hash_changes_and_stale_rejected(self):
        package_path = self.write_package(self.export())
        first = json.loads(self.cli("preview", "--root", str(self.dst),
                                    "--package", str(package_path)).stdout)
        hash1 = first["plan_hash"]
        changed = json.loads(package_path.read_text("utf-8"))
        changed["files"]["allowlist.json"]["projects"]["demo"]["issues"] = [7]
        member = next(m for m in changed["members"] if m["kind"] == "allowlist")
        raw = pkg_mod.canonical_bytes(changed["files"]["allowlist.json"])
        member["sha256"] = hashlib.sha256(raw).hexdigest()
        member["bytes"] = len(raw)
        changed_path = self.write_package(changed, "changed.json")
        second = json.loads(self.cli("preview", "--root", str(self.dst),
                                     "--package", str(changed_path)).stdout)
        self.assertNotEqual(second["plan_hash"], hash1)
        remap_changed = json.loads(self.cli(
            "preview", "--root", str(self.dst), "--package",
            str(package_path), "--remap", "allowlist=allowlist.json").stdout)
        self.assertNotEqual(remap_changed["plan_hash"], hash1)
        # target original bytes changed after preview => old hash refused
        target_allow = self.dst / "allowlist.json"
        target_allow.write_text(
            target_allow.read_text("utf-8") + "\n", encoding="utf-8")
        before = _tree(self.dst)
        proc = self.cli("apply", "--root", str(self.dst), "--package",
                        str(package_path), "--plan-hash", hash1, "--confirm",
                        expect=None)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("plan_hash_mismatch", proc.stdout)
        self.assertEqual(_tree(self.dst), before)

    def test_cli_engine_option_binds_preview_and_apply_to_external_file(self):
        engine = json.loads((self.src / "engine.json").read_text("utf-8"))
        engine["display_tz"] = "UTC"
        _json(self.src / "engine.json", engine)
        package_path = self.write_package(self.export())
        first = _json(self.base / "engine-one.json", {"display_tz": "Asia/Tokyo"})
        second = _json(self.base / "engine-two.json", {"display_tz": "Asia/Tokyo"})
        root_before = (self.dst / "engine.json").read_bytes()
        preview_one = json.loads(self.cli(
            "preview", "--root", str(self.dst), "--package", str(package_path),
            "--engine", str(first)).stdout)
        preview_two = json.loads(self.cli(
            "preview", "--root", str(self.dst), "--package", str(package_path),
            "--engine", str(second)).stdout)
        self.assertTrue(preview_one["ok"], preview_one)
        self.assertNotEqual(preview_one["plan_hash"], preview_two["plan_hash"],
                            "不同真实目标即使内容相同也不能共用 plan_hash")
        out = json.loads(self.cli(
            "apply", "--root", str(self.dst), "--package", str(package_path),
            "--engine", str(first), "--plan-hash", preview_one["plan_hash"],
            "--confirm").stdout)
        self.assertTrue(out["ok"], out)
        self.assertEqual(json.loads(first.read_text("utf-8"))["display_tz"], "UTC")
        self.assertEqual(json.loads(second.read_text("utf-8"))["display_tz"],
                         "Asia/Tokyo")
        self.assertEqual((self.dst / "engine.json").read_bytes(), root_before)

    def test_cli_bad_flags_and_bad_package_nonzero(self):
        package = self.export()
        bad = self.write_package({"schema_version": 9, "files": {}}, "bad.json")
        self.assertNotEqual(self.cli("preview", "--root", str(self.dst),
                                     "--package", str(bad),
                                     expect=None).returncode, 0)
        self.assertNotEqual(self.cli("preview", "--root", str(self.dst),
                                     "--package", str(self.base / "missing.json"),
                                     expect=None).returncode, 0)
        self.assertNotEqual(self.cli("apply", "--root", str(self.dst),
                                     "--package", str(self.write_package(package)),
                                     "--plan-hash", "x", expect=None).returncode, 0)
        self.assertNotEqual(self.cli("bogus", expect=None).returncode, 0)

    def test_cli_apply_without_confirm_exits_two_and_writes_nothing(self):
        package_path = self.write_package(self.export())
        first = json.loads(self.cli("preview", "--root", str(self.dst),
                                    "--package", str(package_path)).stdout)
        before = _tree(self.dst)
        proc = self.cli("apply", "--root", str(self.dst), "--package",
                        str(package_path), "--plan-hash", first["plan_hash"],
                        expect=2)
        self.assertIn("--confirm", proc.stderr)
        self.assertEqual(_tree(self.dst), before)


class SizeBudgets(_Base):
    def test_large_package_over_64k_roundtrip_over_real_http(self):
        layer = self.src / "rules" / "repo"
        layer.mkdir(parents=True)
        (layer / "worker.md").write_text("# worker\n" + "x" * 80000,
                                         encoding="utf-8")
        agent = self.agent(self.src)
        agent["charter"] = {"repo_root": str(layer)}
        _json(self.src / "config" / "agent.json", agent)
        package = self.export()
        self.assertGreater(package["files"]["config/agent.json"].__str__().__len__(),
                           0)
        body = {**package, "remap": {"repo_root": str(self.dst / "layer")}}
        target_layer = self.dst / "layer"
        self.assertGreater(len(json.dumps(body).encode("utf-8")), 64 * 1024)
        (self.dst / "config").mkdir(exist_ok=True)
        server, token = serve.make_server(token="t",
                                           inspect=lambda: view.inspect(self.dst))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(op, suffix, payload):
            url = (f"http://127.0.0.1:{server.server_address[1]}"
                   f"/api/config/{op}/{suffix}.json?t={token}")
            req = urllib.request.Request(
                url, data=json.dumps(payload).encode("utf-8"), method="POST",
                headers={"Content-Type": "application/json",
                         "X-SAFKC-WRITE": "1"})
            try:
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return resp.status, json.loads(resp.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read())

        status, pre = post("config_import", "preview", body)
        self.assertEqual(status, 200, pre)
        self.assertTrue(pre["ok"], pre)
        status, out = post("config_import", "apply",
                           {**body, "confirm": True})
        self.assertEqual(status, 200, out)
        self.assertTrue(out["ok"], out)
        self.assertTrue((target_layer / "worker.md").is_file())
        self.assertEqual(len((target_layer / "worker.md").read_text("utf-8")),
                         80009)

    def test_export_refuses_rule_over_512k_or_over_200_files(self):
        layer = self.src / "rules" / "repo"
        layer.mkdir(parents=True)
        (layer / "big.md").write_text("# big\n" + "y" * (513 * 1024),
                                      encoding="utf-8")
        agent = self.agent(self.src)
        agent["charter"] = {"repo_root": str(layer)}
        _json(self.src / "config" / "agent.json", agent)
        out = service.export(str(self.src), self.agent(self.src),
                             "config_export", {})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "package_budget_exceeded")
        self.assertTrue(any("migration" in line for line in out["errors"]))
        (layer / "big.md").unlink()
        for index in range(201):
            (layer / f"r{index:03d}.md").write_text("# x\n", encoding="utf-8")
        out = service.export(str(self.src), self.agent(self.src),
                             "config_export", {})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "package_budget_exceeded")

    def test_export_refuses_total_package_budget(self):
        package = self.export()
        with mock.patch.object(pkg_mod, "PACKAGE_MAX_BYTES", 100):
            out = service.export(str(self.src), self.agent(self.src),
                                 "config_export", {})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "package_budget_exceeded")
        self.assertTrue(any("migration" in line for line in out["errors"]))
        self.assertTrue(package)


class SensitiveUiRules(_Base):
    def test_normal_package_ui_fields_and_target_hash_preserved(self):
        _json(self.src / "config" / "workbench_ui.json", UI_DOC)
        _json(self.dst / "config" / "workbench_ui.json",
              {"schema_version": 1,
               "workbench_ui": {"password_hash": "pbkdf2_sha256$keepme"}})
        package = self.export()
        ui_member = next(m for m in package["members"]
                         if m["kind"] == "workbench_ui")
        self.assertFalse(ui_member["sensitive"])
        ui = package["files"]["config/workbench_ui.json"]["workbench_ui"]
        self.assertNotIn("password_hash", ui)
        self.assertEqual(ui["leftover_days"], 9)
        pre = service.preview(str(self.dst), self.agent(self.dst),
                              "config_import", package)
        self.assertTrue(pre["ok"], pre)
        self.assertFalse(_contains(pre, "pbkdf2_sha256$keepme"))
        self.assertFalse(_contains(pre, "pbkdf2_sha256$synthetic"))
        out = service.apply(str(self.dst), self.agent(self.dst),
                            "config_import", {**package, "confirm": True})
        self.assertTrue(out["ok"], out)
        self.assertFalse(_contains(out, "pbkdf2_sha256"))
        written = json.loads(
            (self.dst / "config" / "workbench_ui.json").read_text("utf-8"))
        self.assertEqual(written["workbench_ui"]["password_hash"],
                         "pbkdf2_sha256$keepme")
        self.assertEqual(written["workbench_ui"]["session_days"], 12)
        self.assertEqual(written["workbench_ui"]["leftover_days"], 9)

    def test_sensitive_overwrite_and_clear_confirmations(self):
        (self.src / "auth").mkdir(exist_ok=True)
        (self.src / "auth" / "github.env").write_text(
            "GITHUB_TOKEN=synthetic\n", encoding="utf-8")
        _json(self.src / "config" / "workbench_ui.json", UI_DOC)
        _json(self.dst / "config" / "workbench_ui.json",
              {"schema_version": 1,
               "workbench_ui": {"password_hash": "pbkdf2_sha256$old"}})
        package = self.export(body={"include_sensitive": True})
        self.assertTrue(package["include_sensitive"])
        self.assertIn("auth/github.env", package["auth"])
        pre = service.preview(str(self.dst), self.agent(self.dst),
                              "config_import", package)
        self.assertTrue(pre["ok"], pre)
        self.assertFalse(_contains(pre, "pbkdf2_sha256"))
        self.assertFalse(_contains(pre, "R0hUT0tFTj1zeW50aGV0aWM"))
        refused = service.apply(str(self.dst), self.agent(self.dst),
                                "config_import", {**package, "confirm": True})
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["code"],
                         "confirm_sensitive_overwrite_required")
        out = service.apply(str(self.dst), self.agent(self.dst),
                            "config_import", {
                                **package,
                                "confirm_sensitive_overwrite": True,
                                "confirm": True})
        self.assertTrue(out["ok"], out)
        self.assertFalse(_contains(out, "pbkdf2_sha256"))
        written = json.loads(
            (self.dst / "config" / "workbench_ui.json").read_text("utf-8"))
        self.assertEqual(written["workbench_ui"]["password_hash"],
                         "pbkdf2_sha256$synthetic")
        cleared = service.apply(str(self.dst), self.agent(self.dst),
                                "config_import", {
                                    **package,
                                    "deletions": ["workbench_ui.password_hash"],
                                    "include_sensitive": True,
                                    "confirm": True})
        self.assertTrue(cleared["ok"], cleared)
        written = json.loads(
            (self.dst / "config" / "workbench_ui.json").read_text("utf-8"))
        self.assertNotIn("password_hash", written["workbench_ui"])


class LegacyV2(_Base):
    def _v2(self, **extra) -> dict:
        body = {"schema_version": 2,
                "files": {"config/agent.json": self.agent(self.src),
                          "allowlist.json": ALLOWLIST}}
        body.update(extra)
        return body

    def test_v2_preview_allowed_apply_needs_flag(self):
        v2 = self._v2()
        pre = service.preview(str(self.dst), self.agent(self.dst),
                              "config_import", v2)
        self.assertTrue(pre["ok"], pre)
        refused = service.apply(str(self.dst), self.agent(self.dst),
                                "config_import", {**v2, "confirm": True})
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["code"], "allow_legacy_v2_required")
        ok = service.apply(str(self.dst), self.agent(self.dst),
                           "config_import", {**v2, "allow_legacy_v2": True,
                                             "confirm": True})
        self.assertTrue(ok["ok"], ok)

    def test_v2_auth_needs_sensitive_confirmation_and_preview_masks(self):
        v2 = self._v2(auth={"auth/github.env": "R0hUT0tFTj1zeW50aGV0aWQK"})
        pre = service.preview(str(self.dst), self.agent(self.dst),
                              "config_import", v2)
        self.assertTrue(pre["ok"], pre)
        self.assertFalse(_contains(pre, "R0hUT0tFTj1zeW50aGV0aWQK"))
        refused = service.apply(str(self.dst), self.agent(self.dst),
                                "config_import", {**v2, "allow_legacy_v2": True,
                                                  "confirm": True})
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["code"], "sensitive_confirmation_required")
        ok = service.apply(str(self.dst), self.agent(self.dst),
                           "config_import", {**v2, "allow_legacy_v2": True,
                                             "include_sensitive": True,
                                             "confirm": True})
        self.assertTrue(ok["ok"], ok)

    def test_v2_external_ambiguity_and_unknown_version(self):
        ext = self.base / "ext"
        ext.mkdir()
        allow = _json(ext / "allowlist.json", ALLOWLIST)
        agent = self.agent(self.dst)
        agent.setdefault("github", {})["allowlist_file"] = str(allow)
        _json(self.dst / "config" / "agent.json", agent)
        v2 = {"schema_version": 2, "files": {
            "config/agent.json": agent, "allowlist.json": ALLOWLIST}}
        out = service.preview(str(self.dst), agent, "config_import", v2)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "legacy_external_ambiguous")
        unknown = service.preview(str(self.dst), agent, "config_import",
                                  {"schema_version": 1, "files": {}})
        self.assertFalse(unknown["ok"])
        self.assertEqual(unknown["code"], "unsupported_package_version")


if __name__ == "__main__":
    unittest.main()
