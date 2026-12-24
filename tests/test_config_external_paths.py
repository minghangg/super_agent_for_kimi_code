"""External config members: bindings, remap, declaration consistency and rollback."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import (
    workbench_config_bindings as bindings,
    workbench_config_service as service,
    workbench_config_write as writer,
    workbench_engine_config as engine_mod,
    workbench_external_proof as proof,
    workbench_service,
)

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "issues": [1]},
    },
}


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


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.src = self.base / "src"
        self.dst = self.base / "dst"
        workbench_service.init(str(self.src))
        workbench_service.init(str(self.dst))
        _json(self.src / "allowlist.json", ALLOWLIST)
        self.agent = json.loads(
            (self.src / "config" / "agent.json").read_text("utf-8"))

    def tearDown(self):
        self._tmp.cleanup()

    def export(self, *, engine=None, agent=None):
        out = service.export(str(self.src), agent or self.agent,
                             "config_export", {}, engine=engine)
        self.assertTrue(out["ok"], out)
        return json.loads(out["text"])

    def preview(self, package, *, engine=None, **options):
        doc = json.loads(
            (self.dst / "config" / "agent.json").read_text("utf-8"))
        return service.preview(str(self.dst), doc, "config_import",
                               {**package, **options}, engine=engine)

    def apply(self, package, *, engine=None, **options):
        doc = json.loads(
            (self.dst / "config" / "agent.json").read_text("utf-8"))
        return service.apply(str(self.dst), doc, "config_import",
                             {**package, **options, "confirm": True}, engine=engine)


class BindingResolution(unittest.TestCase):
    def test_root_project_session_and_external_bindings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            allow = {"projects": {"demo": {"repo": "o/d", "cwd": "work"}}}
            doc = {"paths": {"sessions_dir": "sess"}}
            path, problem = bindings.resolve_binding(
                "root://config/agent.json", root=root)
            self.assertEqual(problem, "")
            self.assertEqual(path, (root / "config" / "agent.json").resolve())
            path, problem = bindings.resolve_binding(
                "project://demo/cwd", root=root, allowlist=allow)
            self.assertEqual(problem, "")
            self.assertEqual(path, (root / "work").resolve())
            path, problem = bindings.resolve_binding(
                "session://root", root=root, doc=doc)
            self.assertEqual(problem, "")
            self.assertEqual(path, (root / "sess").resolve())
            path, problem = bindings.resolve_binding(
                "external:engine", root=root)
            self.assertIsNone(path)
            self.assertIn("remap", problem)
            path, problem = bindings.resolve_binding(
                "root://../outside.json", root=root)
            self.assertIsNone(path)
            self.assertTrue(problem)


class ExternalAllowlistRemap(_Base):
    def setUp(self):
        super().setUp()
        self.ext_src = self.base / "ext-src"
        self.ext_src.mkdir()
        self.allow_path = _json(self.ext_src / "myallow.json", ALLOWLIST)
        self.agent.setdefault("github", {})[
            "allowlist_file"] = str(self.allow_path)
        _json(self.src / "config" / "agent.json", self.agent)

    def test_export_records_external_binding_not_basename(self):
        package = self.export()
        member = next(m for m in package["members"] if m["kind"] == "allowlist")
        self.assertEqual(member["source_binding"], "external:allowlist")
        self.assertEqual(member["target_binding"], "external:allowlist")
        self.assertIn("external:allowlist", package["files"])
        self.assertNotIn("myallow.json", package["files"])

    def test_preview_without_remap_refuses_unresolved_binding(self):
        package = self.export()
        before = proof.snapshot(self.allow_path)
        out = self.preview(package)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "unresolved_binding")
        self.assertIn("external:allowlist", " ".join(out["errors"]))
        self.assertEqual(proof.snapshot(self.allow_path), before)

    def test_remap_apply_updates_declaration_and_landing_together(self):
        package = self.export()
        target_allow = self.base / "ext-dst" / "myallow.json"
        root_allow = json.loads(
            (self.dst / "allowlist.json").read_text("utf-8"))
        root_before = (self.dst / "allowlist.json").read_bytes()
        meta_before = proof.snapshot(target_allow)
        remap = {"allowlist": str(target_allow)}
        pre = self.preview(package, remap=remap)
        self.assertTrue(pre["ok"], pre)
        self.assertFalse(_contains(pre, str(self.ext_src)))
        self.assertFalse(_contains(pre, str(target_allow.parent)))
        self.assertEqual(proof.snapshot(target_allow), meta_before)
        out = self.apply(package, remap=remap)
        self.assertTrue(out["ok"], out)
        self.assertFalse(_contains(out, str(target_allow.parent)))
        self.assertTrue(target_allow.is_file())
        declaration = json.loads(
            (self.dst / "config" / "agent.json").read_text("utf-8")
        )["github"]["allowlist_file"]
        self.assertEqual(Path(declaration).resolve(), target_allow.resolve())
        self.assertEqual((self.dst / "allowlist.json").read_bytes(), root_before)
        self.assertNotEqual(
            json.loads((self.dst / "allowlist.json").read_text("utf-8")),
            ALLOWLIST, "旧行为会把根外 allowlist 写到根内副本，未同步声明")

    def test_remap_still_updates_declaration_when_old_path_is_gone(self):
        package = self.export()
        self.allow_path.unlink()
        target = self.base / "ext-dst" / "myallow.json"
        remap = {"allowlist": str(target)}
        pre = self.preview(package, remap=remap)
        self.assertTrue(pre["ok"], pre)
        out = self.apply(package, remap=remap)
        self.assertTrue(out["ok"], out)
        self.assertTrue(target.is_file())
        declaration = json.loads(
            (self.dst / "config" / "agent.json").read_text("utf-8")
        )["github"]["allowlist_file"]
        self.assertEqual(Path(declaration).resolve(), target.resolve())

    def test_multi_file_failure_rolls_back_external_and_root(self):
        package = self.export()
        target_allow = self.base / "ext-dst" / "myallow.json"
        _json(target_allow, {**ALLOWLIST, "projects": {}})
        before_ext = target_allow.read_bytes()
        before_root = {
            p.relative_to(self.dst).as_posix(): p.read_bytes()
            for p in self.dst.rglob("*")
            if p.is_file() and "backups" not in p.parts}
        original = writer.Journal.write
        calls = {"n": 0}

        def flaky(journal, payload):
            calls["n"] += 1
            if calls["n"] == 2:
                raise writer.WriteError("注入第二个目标写入失败")
            return original(journal, payload)

        with mock.patch.object(writer.Journal, "write", flaky):
            out = self.apply(package, remap={"allowlist": str(target_allow)})
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "write_failed")
        self.assertEqual(target_allow.read_bytes(), before_ext)
        after_root = {
            p.relative_to(self.dst).as_posix(): p.read_bytes()
            for p in self.dst.rglob("*")
            if p.is_file() and "backups" not in p.parts}
        self.assertEqual(after_root, before_root)


class OtherExternalMembers(_Base):
    def test_external_engine_model_gh_overlay_and_roles_roundtrip(self):
        ext = self.base / "ext"
        ext.mkdir()
        # engine external
        engine_file = _json(ext / "engine-real.json", {
            "mode": "observe", "role": "supervisor", "state_dir": "data"})
        ctx = engine_mod.resolve(self.src, explicit=str(engine_file))
        # gh projects + model profiles external declared in agent
        gh_file = _json(ext / "gh.json", {"projects": {"demo": "owner/real"}})
        model_file = _json(ext / "models.json", {
            "schema_version": 1, "rotation": [{"model": "m", "effort": "high"}],
            "profiles": {"qa": {"model": "m", "effort": "high"}}})
        allow_file = _json(ext / "allow.json", ALLOWLIST)
        overlay_file = _json(ext / "allow.local.json",
                             {"projects": {"demo": {"repo": "owner/real"}}})
        self.agent.setdefault("github", {}).update({
            "allowlist_file": str(allow_file),
            "projects_file": str(gh_file)})
        self.agent["models"] = {"profiles_file": str(model_file)}
        _json(self.src / "config" / "agent.json", self.agent)
        roles_src = _json(self.base / "roles-src.json",
                          {"roles": {"worker": {"aliases": ["wk"],
                                                "prefix": "WK"}}})
        with mock.patch.dict(os.environ, {"SAFKC_ROLES_FILE": str(roles_src)}):
            package = self.export(engine=ctx)
        kinds = {m["kind"]: m["target_binding"] for m in package["members"]}
        self.assertEqual(kinds["engine"], "external:engine")
        self.assertEqual(kinds["allowlist"], "external:allowlist")
        self.assertEqual(kinds["allowlist_overlay"], "external:overlay")
        self.assertEqual(kinds["gh_projects"], "external:gh_projects")
        self.assertEqual(kinds["model_profiles"], "external:model_profiles")
        self.assertEqual(kinds["roles"], "external:roles")
        shutil.rmtree(ext)
        tgt = self.base / "ext-target"
        remap = {
            "engine": str(tgt / "engine.json"),
            "allowlist": str(tgt / "allow.json"),
            "overlay": str(tgt / "allow.local.json"),
            "gh_projects": str(tgt / "gh.json"),
            "model_profiles": str(tgt / "models.json"),
            "roles": str(tgt / "roles.json"),
        }
        no_remap = self.preview(package)
        self.assertFalse(no_remap["ok"])
        self.assertEqual(no_remap["code"], "unresolved_binding")
        pre = self.preview(package, remap=remap)
        self.assertTrue(pre["ok"], pre)
        self.assertFalse(_contains(pre, str(tgt)))
        out = self.apply(package, remap=remap)
        self.assertTrue(out["ok"], out)
        self.assertFalse(_contains(out, str(tgt)))
        for name in ("engine.json", "allow.json", "allow.local.json",
                     "gh.json", "models.json", "roles.json"):
            self.assertTrue((tgt / name).is_file(), name)
        agent = json.loads(
            (self.dst / "config" / "agent.json").read_text("utf-8"))
        self.assertEqual(Path(agent["github"]["allowlist_file"]).resolve(),
                         (tgt / "allow.json").resolve())
        self.assertEqual(Path(agent["github"]["projects_file"]).resolve(),
                         (tgt / "gh.json").resolve())
        self.assertEqual(Path(agent["models"]["profiles_file"]).resolve(),
                         (tgt / "models.json").resolve())


class RootEngineToExternalTarget(_Base):
    def test_root_engine_package_uses_context_or_remap_target(self):
        engine = json.loads((self.src / "engine.json").read_text("utf-8"))
        engine["display_tz"] = "UTC"
        _json(self.src / "engine.json", engine)
        package = self.export()
        root_before = (self.dst / "engine.json").read_bytes()
        for use_remap in (False, True):
            with self.subTest(use_remap=use_remap):
                external = _json(self.base / f"engine-{use_remap}.json",
                                 {"display_tz": "Asia/Tokyo"})
                options = ({"remap": {"engine": str(external)}} if use_remap else
                           {"engine": engine_mod.resolve(
                               self.dst, explicit=str(external))})
                pre = self.preview(package, **options)
                self.assertTrue(pre["ok"], pre)
                member = next(row for row in pre["evidence"]["members"]
                              if row["kind"] == "engine")
                self.assertEqual(member["target"], "external:engine")
                out = self.apply(package, plan_hash=pre["evidence"]["plan_hash"],
                                 **options)
                self.assertTrue(out["ok"], out)
                self.assertEqual(json.loads(external.read_text("utf-8"))["display_tz"],
                                 "UTC")
                self.assertEqual((self.dst / "engine.json").read_bytes(), root_before)


class DefaultOutsideRolesTable(_Base):
    """The default role table lives in the checkout, outside the root."""

    def test_default_root_outside_roles_table_roundtrip(self):
        from super_agent import role_config

        checkout = self.base / "checkout"
        roles = _json(checkout / "config" / "roles.local.json",
                      {"roles": {"worker": {"aliases": ["wk"],
                                            "prefix": "WK"}}})
        env = {k: v for k, v in os.environ.items()
               if k != "SAFKC_ROLES_FILE"}
        with mock.patch.object(role_config, "CHECKOUT", checkout), \
                mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(role_config.table_path(), roles)
            package = self.export()
            member = next(m for m in package["members"]
                          if m["kind"] == "roles")
            self.assertEqual(member["source_binding"], "external:roles")
            self.assertEqual(member["target_binding"], "external:roles")
            shutil.rmtree(checkout)
            target = self.base / "roles-dst" / "roles.local.json"
            no_remap = self.preview(package)
            self.assertFalse(no_remap["ok"])
            self.assertEqual(no_remap["code"], "unresolved_binding")
            pre = self.preview(package, remap={"roles": str(target)})
            self.assertTrue(pre["ok"], pre)
            out = self.apply(package, remap={"roles": str(target)})
            self.assertTrue(out["ok"], out)
            self.assertEqual(
                json.loads(target.read_text("utf-8")),
                {"roles": {"worker": {"aliases": ["wk"], "prefix": "WK"}}})


class PathFieldRewriting(_Base):
    def test_cwd_rules_root_and_provider_path_options_are_rewritten(self):
        old_cwd = self.base / "old-project"
        new_cwd = self.base / "new-project"
        old_rules = self.base / "old-rules"
        new_rules = self.base / "new-rules"
        old_fixture = self.base / "old-fixture.json"
        new_fixture = self.base / "new-fixture.json"
        for path in (old_cwd, new_cwd, old_rules, new_rules):
            path.mkdir()
        old_fixture.write_text("{}", encoding="utf-8")
        new_fixture.write_text("{}", encoding="utf-8")
        allow = {
            "schema_version": 1,
            "defaults": {"mode": "observe", "creation_mode": "pm_created"},
            "projects": {
                "demo": {
                    "repo": "owner/demo", "cwd": str(old_cwd),
                    "rules_root": str(old_rules),
                    "issues": [1], "credential": "auth/projects/demo.env",
                    "source": {"provider": "fixture", "options": {
                        "fixture": str(old_fixture),
                        "credential_ref": "auth/projects/demo.env",
                        "other_option": str(old_fixture),
                    }},
                },
            },
        }
        _json(self.src / "allowlist.json", allow)
        package = self.export()
        remap = {
            str(old_cwd): str(new_cwd),
            str(old_rules): str(new_rules),
            str(old_fixture): str(new_fixture),
        }
        pre = self.preview(package, remap=remap)
        self.assertTrue(pre["ok"], pre)
        out = self.apply(package, remap=remap)
        self.assertTrue(out["ok"], out)
        written = json.loads(
            (self.dst / "allowlist.json").read_text("utf-8"))
        entry = written["projects"]["demo"]
        self.assertEqual(Path(entry["cwd"]).resolve(), new_cwd.resolve())
        self.assertEqual(Path(entry["rules_root"]).resolve(), new_rules.resolve())
        options = entry["source"]["options"]
        self.assertEqual(Path(options["fixture"]).resolve(), new_fixture.resolve())
        self.assertEqual(options["credential_ref"], "auth/projects/demo.env")
        self.assertEqual(options["other_option"], str(old_fixture))
        self.assertEqual(entry["credential"], "auth/projects/demo.env")

    def test_binding_values_materialize_inside_target(self):
        allow = {
            "schema_version": 1,
            "defaults": {"mode": "observe", "creation_mode": "pm_created"},
            "projects": {"demo": {"repo": "owner/demo", "cwd": "."}},
        }
        _json(self.src / "allowlist.json", allow)
        package = self.export()
        package["files"]["allowlist.json"]["projects"]["demo"]["cwd"] = \
            "root://work/demo"
        member = next(m for m in package["members"]
                      if m["kind"] == "allowlist")
        from super_agent import workbench_config_package as pkg_mod
        raw = pkg_mod.canonical_bytes(package["files"]["allowlist.json"])
        import hashlib
        member["sha256"] = hashlib.sha256(raw).hexdigest()
        member["bytes"] = len(raw)
        pre = self.preview(package)
        self.assertTrue(pre["ok"], pre)
        out = self.apply(package)
        self.assertTrue(out["ok"], out)
        written = json.loads(
            (self.dst / "allowlist.json").read_text("utf-8"))
        self.assertEqual(written["projects"]["demo"]["cwd"], "work/demo")


if __name__ == "__main__":
    unittest.main()
