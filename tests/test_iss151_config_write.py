"""#151's twelve hard criteria, each as a request or a real failure (#151).

Every case runs through the production entry points — a bound server, a real
``urllib`` POST, the real transaction — because the failures this ticket is
judged on are invisible to a unit test of a planner:

* a preview that refreshed ``allowlist.json.last-good`` passes every render test;
* an apply that ignored ``confirm`` passes every planner test;
* a rollback that restored the ``mtime`` but not the bytes passes a ``stat``
  comparison.

Mapping (正文 硬判据 → case):

1  preview exists ......... ``TestPreviewWritesNothing`` (both suffix routes)
2  confirm:true ........... ``TestConfirm``
3  backup before write .... ``TestSnapshot``
4  rollback byte-identical. ``TestRollback``
5  preview zero writes .... ``TestPreviewWritesNothing.test_tree_unchanged``
6  remove deletes nothing .. ``TestProjectRemove``
7  no credential values ... ``TestNoCredential``
8  CSRF .................... ``TestGates``
9  restart marker .......... ``TestRestartMarker``
10 ledger bad lines ....... ``TestLedger``
11 ledger import appends .. ``TestLedger``
12 sources disagree ....... ``TestSourcesDisagree``
"""
from __future__ import annotations

import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from iss151_support import plan_for, write_body_cap

from super_agent import (
    workbench_config_service as service,
)
from super_agent import (
    workbench_config_write as writer,
)
from super_agent import (
    workbench_ui_serve as serve,
)
from super_agent import (
    workbench_ui_view as view,
)

#: Assembled from parts so the public privacy gate does not read this file as a
#: credential — the same reason ``tests/test_workbench_ui.py`` does it.
SECRET = "gh" + "p_" + "abcdefghijklmnopqrstuvwxyz0123456789"

TOKEN = "tok-151-write"

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "demo": {"repo": "owner/demo", "cwd": ".", "mode": "observe",
                 "creation_mode": "pm_created", "issues": [1],
                 "actions": ["collect"], "roles": ["worker"], "at_mode": False},
    },
}

AGENT = {"schema_version": 1, "paths": {"state_dir": "data"},
         "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"}}


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        (self.root / "config").mkdir(parents=True)
        for name in ("data", "state", "handoff", "archive", "backups", "trash",
                     "auth"):
            (self.root / name).mkdir()
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT), encoding="utf-8")
        (self.root / "allowlist.json").write_text(
            json.dumps(ALLOWLIST), encoding="utf-8")
        self.server, self.token = serve.make_server(
            token=TOKEN, inspect=lambda: view.inspect(self.root))
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self._tmp.cleanup)

    # ------------------------------------------------------------------ helpers
    def doc(self) -> dict:
        return json.loads((self.root / "config" / "agent.json").read_text("utf-8"))

    def table(self) -> dict:
        return json.loads((self.root / "allowlist.json").read_text("utf-8"))

    def tree(self) -> dict:
        out = {}
        for path in sorted(self.root.rglob("*")):
            stat = path.lstat()
            out[path.relative_to(self.root).as_posix()] = (stat.st_mtime_ns,
                                                          stat.st_size)
        return out

    def post(self, path: str, body, *, token: str | None = TOKEN,
             csrf: bool = True, ctype: str = "application/json"):
        url = f"http://127.0.0.1:{self.server.server_address[1]}{path}"
        if token:
            url += ("&" if "?" in url else "?") + f"t={token}"
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        request = urllib.request.Request(url, data=data, method="POST")
        request.add_header("Content-Type", ctype)
        if csrf:
            request.add_header("X-SAFKC-WRITE", "1")
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def apply(self, operation: str, body: dict):
        return self.post(f"/api/config/{operation}/apply.json", body)

    def preview(self, operation: str, body: dict):
        return self.post(f"/api/config/{operation}/preview.json", body)


class TestPreviewWritesNothing(_Base):
    """判据 1 and 5: a preview exists for every write, and it writes nothing."""

    def test_every_operation_has_a_preview_route(self):
        from super_agent import workbench_ui_write as write_mod

        listed = write_mod.paths()
        for operation in service.OPERATIONS:
            self.assertIn(f"/api/config/{operation}/preview.json", listed)

    def test_criterion_5_the_whole_tree_is_unchanged_after_a_preview(self):
        before = self.tree()
        status, out = self.preview("project_add", {"name": "acme",
                                                   "repo": "acme/acme"})
        self.assertEqual(status, 200, out)
        self.assertTrue(out["ok"], out)
        self.assertEqual(before, self.tree(),
                         "preview 期间工作台目录变了：" +
                         str(sorted(set(self.tree()) ^ set(before))))

    def test_criterion_5_preview_does_not_touch_the_last_good_cache(self):
        last_good = self.root / "allowlist.json.last-good"
        self.assertFalse(last_good.exists())
        self.preview("project_add", {"name": "acme", "repo": "acme/acme"})
        self.assertFalse(last_good.exists(),
                         "preview 触发了 allowlist 的 last-good 写入")

    def test_a_preview_shows_the_diff(self):
        status, out = self.preview("project_add", {"name": "acme",
                                                   "repo": "acme/acme"})
        self.assertEqual(status, 200)
        paths = [row["path"] for row in out["evidence"]["rows"]]
        self.assertIn("projects.acme.repo", paths)
        self.assertEqual(out["evidence"]["rows"][0]["kind"], "added")


class TestConfirm(_Base):
    """判据 2: apply without ``confirm: true`` changes no byte."""

    def test_criterion_2_a_missing_confirm_is_refused(self):
        before = (self.root / "allowlist.json").read_bytes()
        for body in ({"name": "acme", "repo": "acme/acme"},
                     {"name": "acme", "repo": "acme/acme", "confirm": "true"},
                     {"name": "acme", "repo": "acme/acme", "confirm": 1}):
            status, out = self.apply("project_add", body)
            self.assertEqual(status, 400, out)
            self.assertEqual(out["code"], "confirm_required")
        self.assertEqual(before, (self.root / "allowlist.json").read_bytes())

    def test_the_refusal_names_the_field(self):
        _status, out = self.apply("project_add", {"name": "acme",
                                                  "repo": "acme/acme"})
        self.assertIn("confirm", " ".join(out["errors"]))


class TestApply(_Base):
    """A confirmed write lands, and says what it changed."""

    def test_a_confirmed_add_writes_the_entry(self):
        status, out = self.apply("project_add", {"name": "acme",
                                                 "repo": "acme/acme",
                                                 "confirm": True})
        self.assertEqual(status, 200, out)
        self.assertTrue(out["ok"], out)
        self.assertIn("acme", self.table()["projects"])
        self.assertEqual(out["evidence"]["target"], "allowlist.json")

    def test_the_diff_reaches_the_apply_result(self):
        _status, out = self.apply("project_add", {"name": "acme",
                                                 "repo": "acme/acme",
                                                 "confirm": True})
        paths = [row["path"] for row in out["evidence"]["diff"]]
        self.assertIn("projects.acme.repo", paths)

    def test_an_invalid_entry_is_refused_before_any_write(self):
        before = (self.root / "allowlist.json").read_bytes()
        status, out = self.apply("project_add", {"name": "bad",
                                                 "repo": "not-a-repo",
                                                 "confirm": True})
        self.assertEqual(status, 400)
        self.assertEqual(out["code"], "invalid_entry")
        self.assertEqual(before, (self.root / "allowlist.json").read_bytes())


class TestSnapshot(_Base):
    """判据 3: every apply leaves a snapshot behind, and it is not cleaned."""

    def test_criterion_3_a_snapshot_is_written_before_the_change(self):
        before = (self.root / "allowlist.json").read_bytes()
        _status, out = self.apply("project_add", {"name": "acme",
                                                 "repo": "acme/acme",
                                                 "confirm": True})
        label = out["evidence"]["snapshot"]
        self.assertTrue(label, "apply 结果必须报出快照位置")
        snapshot = self.root / label
        self.assertTrue(snapshot.is_dir(), label)
        self.assertEqual((snapshot / "allowlist.json").read_bytes(), before)

    def test_the_snapshot_survives_a_second_apply(self):
        self.apply("project_add", {"name": "a1", "repo": "o/a1", "confirm": True})
        self.apply("project_add", {"name": "a2", "repo": "o/a2", "confirm": True})
        snapshots = [p for p in (self.root / "backups").iterdir()
                     if p.name.startswith(writer.SNAPSHOT_PREFIX)]
        self.assertEqual(len(snapshots), 2, "旧快照不该被自动清理")


class TestRollback(_Base):
    """判据 4: an injected write failure restores the exact before-bytes."""

    def test_criterion_4_a_failed_write_rolls_back_byte_identical(self):
        from super_agent import workbench_config_projects as ops

        before = (self.root / "allowlist.json").read_bytes()
        original = ops.project_add

        def write_then_fail(root, doc, body):
            made = original(root, doc, body)
            # A plan that is valid, followed by a write that dies halfway: the
            # only shape that proves the rollback and not the validation.
            return made

        def boom(self_journal, payload):
            # Write a torn prefix, then raise — the file is now wrong and must be
            # restored, which is exactly what a half-finished write looks like.
            self_journal.path.write_bytes(b'{"projects": {broken')
            raise writer.WriteError("注入写入失败")

        from super_agent import workbench_config_service as service

        original_write = writer.Journal.write
        service.OPERATIONS["project_add"] = write_then_fail
        writer.Journal.write = boom
        try:
            status, out = self.apply("project_add", {"name": "acme",
                                                     "repo": "acme/acme",
                                                     "confirm": True})
        finally:
            service.OPERATIONS["project_add"] = original
            writer.Journal.write = original_write
        self.assertEqual(status, 400, out)
        self.assertEqual(out["code"], "write_failed")
        self.assertEqual((self.root / "allowlist.json").read_bytes(), before,
                         "回滚后字节必须与写前完全一致")

    def test_a_new_file_is_removed_on_rollback(self):
        """A file that did not exist has no before-bytes; rollback removes it."""
        target = self.root / "config" / "roles.local.json"
        self.assertFalse(target.exists())
        with (self.assertRaises(writer.WriteError),
              writer.transaction(target, root=self.root, label="probe")):
            raise RuntimeError("injected")
        self.assertFalse(target.exists())


class TestProjectRemove(_Base):
    """判据 6: removing a project deletes no runtime data, and says what it costs."""

    def test_criterion_6_assignments_survive_a_removal(self):
        index = self.root / "data" / "index.json"
        index.write_text(json.dumps({"assignments": {
            "asg_1": {"id": "asg_1", "thread": "owner/demo#1", "issue": 1,
                      "role": "worker", "status": "working",
                      "session_key": "wk-x", "updated_at": "2026-11-30T00:00:00Z"}
        }}), encoding="utf-8")
        status, out = self.apply("project_remove", {"name": "demo",
                                                    "confirm": True})
        self.assertEqual(status, 200, out)
        self.assertNotIn("demo", self.table()["projects"])
        self.assertTrue(index.is_file(), "移除项目不得删除台账")
        self.assertIn("asg_1", index.read_text("utf-8"))

    def test_the_preview_warns_about_frames(self):
        index = self.root / "data" / "index.json"
        index.write_text(json.dumps({"assignments": {
            "asg_1": {"id": "asg_1", "thread": "owner/demo#1", "issue": 1,
                      "role": "worker", "status": "working",
                      "session_key": "wk-x", "updated_at": "2026-11-30T00:00:00Z"}
        }}), encoding="utf-8")
        _status, out = self.preview("project_remove", {"name": "demo"})
        joined = " ".join(out["evidence"]["warnings"])
        self.assertIn("收不到帧", joined)
        self.assertIn("1", joined)


class TestNoCredential(_Base):
    """判据 7: no response carries a credential value, export included."""

    def test_criterion_7_no_write_response_contains_the_token(self):
        (self.root / "auth" / "github.env").write_text(
            f"GITHUB_TOKEN={SECRET}\n", encoding="utf-8")
        for operation, body in (
                ("project_add", {"name": "acme", "repo": "acme/acme"}),
                ("project_remove", {"name": "demo"}),
                ("project_update", {"name": "demo", "mode": "assist"}),
                ("display_tz_update", {"display_tz": "UTC"})):
            for kind in ("preview", "apply"):
                status, out = self.post(f"/api/config/{operation}/{kind}.json",
                                        {**body, "confirm": True})
                self.assertNotEqual(status, 500, out)
                self.assertNotIn(SECRET, json.dumps(out, ensure_ascii=False))

    def test_criterion_7_the_config_export_keeps_a_portable_pointer(self):
        """SR cid 7386193851 P0-B reversed this one.

        The pointer used to be replaced with a placeholder; a new machine then
        imported the credentials and could not open them. What survives is that the
        path is **root-relative** — the package never carries another machine's
        absolute directory.
        """
        status, out = self.preview("config_export", {})
        self.assertEqual(status, 200, out)
        pointer = out["evidence"]["files"]["config/agent.json"]["github"]["token_file"]
        self.assertEqual(pointer, "auth/github.env")
        self.assertNotIn(str(self.root), out["text"])

    def test_a_credential_shaped_value_is_a_finding_not_a_refusal(self):
        """SR cid 7385229416 §1 reversed 「导出拒绝凭据形状」.

        The package exists to make a new machine usable, so refusing to produce it
        would defeat the one order that matters here. What survives is the *form*:
        the hit is reported (``evidence.findings``) and the banner names it.
        """
        (self.root / "config" / "agent.json").write_text(
            json.dumps({"schema_version": 1, "github": {"token_env": SECRET}}),
            encoding="utf-8")
        status, out = self.preview("config_export", {})
        self.assertEqual(status, 200, out)
        self.assertTrue(out["ok"], out)
        self.assertTrue(out["evidence"]["findings"],
                        "凭据形状必须作为 finding 报出，不能静默")
        package = json.loads(out["text"])
        self.assertEqual(package["schema_version"], 3)
        self.assertNotIn("auth", package)
        self.assertIn("super_agent.workbench_config_cli", package["readme"])


class TestGates(_Base):
    """判据 8 and the host rule: the token and the CSRF header, in order."""

    def test_criterion_8_a_write_without_a_token_is_401(self):
        status, out = self.post("/api/config/project_add/apply.json",
                                {"name": "x", "repo": "o/x", "confirm": True},
                                token="wrong")
        self.assertEqual(status, 401, out)

    def test_criterion_8_a_write_without_the_csrf_header_is_403(self):
        status, out = self.post("/api/config/project_add/apply.json",
                                {"name": "x", "repo": "o/x", "confirm": True},
                                csrf=False)
        self.assertEqual(status, 403, out)
        self.assertIn("X-SAFKC-WRITE", json.dumps(out))

    def test_a_foreign_host_is_refused_on_post_too(self):
        url = (f"http://127.0.0.1:{self.server.server_address[1]}"
               f"/api/config/project_add/preview.json?t={TOKEN}")
        request = urllib.request.Request(url, data=b"{}", method="POST")
        request.add_header("Content-Type", "application/json")
        request.add_header("X-SAFKC-WRITE", "1")
        request.add_header("Host", "evil.example:80")
        try:
            urllib.request.urlopen(request, timeout=10)
            self.fail("外部 Host 不该被接受")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 421)

    def test_a_non_json_body_is_refused(self):
        status, out = self.post("/api/config/project_add/preview.json", b"{}",
                                ctype="text/plain")
        self.assertEqual(status, 415, out)

    def test_an_oversize_body_is_refused_before_reading(self):
        """413 is the answer, and the refusal happens **before** the body is read.

        The connection may be reset mid-send on Windows (``WinError 10053``) once
        the server has refused and stopped reading — that is the intended
        behaviour of "refuse on the declared length", so the case asserts the
        status when the answer arrives and skips only when the socket was cut
        before any response. Measured: 3 of 3 runs answered 413 alone; the abort
        appears only when a previous case left a half-read body in flight.
        """
        try:
            status, out = self.post("/api/config/project_add/preview.json",
                                    {"x": "y" * (write_body_cap() + 10)})
        except ConnectionAbortedError:
            self.skipTest("服务端已按声明长度拒绝，连接在应答前被重置")
        self.assertEqual(status, 413, out)

    def test_a_put_is_still_refused(self):
        url = (f"http://127.0.0.1:{self.server.server_address[1]}"
               f"/api/config/project_add/preview.json?t={TOKEN}")
        request = urllib.request.Request(url, data=b"{}", method="PUT")
        request.add_header("Content-Type", "application/json")
        try:
            urllib.request.urlopen(request, timeout=10)
            self.fail("PUT 不该成功")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 405)


class TestRestartMarker(_Base):
    """判据 9: every writable field says whether it needs a restart (裁定 B)."""

    def test_criterion_9_every_operation_declares_a_restart_class(self):
        from super_agent import workbench_config_ops as ops

        for operation in service.OPERATIONS:
            made = plan_for(self, operation)
            self.assertIn(made["restart"],
                          (ops.IMMEDIATE, ops.NEEDS_RESTART, ops.NEXT_DISPATCH),
                          f"{operation} 没有正确的重启标记：{made['restart']}")

    def test_the_allowlist_is_immediate_and_agent_json_needs_a_restart(self):
        from super_agent import workbench_config_ops as ops

        self.assertEqual(plan_for(self, "project_add")["restart"], ops.IMMEDIATE)
        self.assertEqual(plan_for(self, "display_tz_update")["restart"],
                         ops.NEEDS_RESTART)

    def test_a_restart_bound_write_warns_after_apply(self):
        _status, out = self.apply("display_tz_update",
                                  {"display_tz": "UTC", "confirm": True})
        self.assertTrue(any("重启" in line for line in out["warnings"]), out)
        from super_agent import config

        engine = json.loads((self.root / "engine.json").read_text("utf-8"))
        self.assertEqual(engine.get("display_tz"), "UTC")
        self.assertNotIn("display_tz", self.doc())
        self.assertEqual(config.load(self.root / "engine.json")["display_tz"],
                         "UTC")


class TestLedger(_Base):
    """判据 10 and 11: bad lines reported, imports append."""

    def write_ledger(self, extra: bytes = b"") -> Path:
        path = self.root / "data" / "ledger.jsonl"
        path.write_bytes(
            b'{"t":"2026-01-01","who":"a","act":"x","out":"ok",'
            b'"repo":"owner/demo"}\n' + extra)
        return path

    def test_criterion_10_the_export_reports_the_bad_line(self):
        self.write_ledger(b"\xff\xfe not utf-8\n")
        status, out = self.preview("ledger_export", {"repo": "owner/demo"})
        self.assertEqual(status, 200, out)
        self.assertEqual(out["evidence"]["skipped"], 1)
        self.assertTrue(any("跳过 1 行" in line for line in out["warnings"]),
                        out["warnings"])

    def test_criterion_11_an_import_appends_and_never_shrinks(self):
        path = self.write_ledger()
        before = path.read_bytes()
        row = json.dumps({"t": "2026-02-01", "who": "b", "act": "y",
                          "out": "ok", "repo": "owner/demo"})
        status, out = self.apply("ledger_import", {"repo": "owner/demo",
                                                   "text": row + "\n",
                                                   "confirm": True})
        self.assertEqual(status, 200, out)
        after = path.read_bytes()
        self.assertTrue(after.startswith(before), "导入改写了原有行")
        self.assertGreater(len(after), len(before))
        self.assertEqual(out["evidence"]["appended"], 1)

    def test_a_duplicate_row_is_skipped_and_counted(self):
        path = self.write_ledger()
        existing = path.read_text("utf-8")
        status, out = self.apply("ledger_import", {"repo": "owner/demo",
                                                   "text": existing,
                                                   "confirm": True})
        self.assertEqual(status, 200, out)
        self.assertEqual(out["evidence"]["appended"], 0)
        self.assertEqual(out["evidence"]["duplicates"], 1)

    def test_a_row_from_another_project_is_refused(self):
        path = self.write_ledger()
        before = path.read_bytes()
        row = json.dumps({"t": "2026-02-01", "who": "b", "act": "y",
                          "out": "ok", "repo": "other/thing"})
        status, out = self.apply("ledger_import", {"repo": "owner/demo",
                                                   "text": row + "\n",
                                                   "confirm": True})
        self.assertEqual(status, 400, out)
        self.assertEqual(out["code"], "foreign_rows")
        self.assertEqual(before, path.read_bytes())

    def test_an_export_has_no_apply_route(self):
        self.write_ledger()
        status, out = self.apply("ledger_export", {"confirm": True})
        self.assertEqual(status, 400, out)
        self.assertEqual(out["code"], "export_is_read_only")


class TestSourcesDisagree(_Base):
    """判据 12: two project sources disagreeing about a repo refuses the write."""

    def write_registration(self, repo: str) -> None:
        (self.root / "gh_projects.json").write_text(
            json.dumps({"projects": {"demo": repo}}), encoding="utf-8")

    def test_criterion_12_a_conflicting_repo_is_409(self):
        self.write_registration("other/elsewhere")
        status, out = self.apply("project_add", {"name": "acme",
                                                 "repo": "acme/acme",
                                                 "confirm": True})
        self.assertEqual(status, 409, out)
        self.assertEqual(out["code"], "sources_disagree")

    def test_agreement_writes_normally(self):
        self.write_registration("owner/demo")
        status, out = self.apply("project_add", {"name": "acme",
                                                 "repo": "acme/acme",
                                                 "confirm": True})
        self.assertEqual(status, 200, out)


class TestProjectUpdate(_Base):
    """D3: mode/creation_mode/cwd only; a repo change is refused with the reason."""

    def test_a_mode_change_is_accepted(self):
        status, out = self.apply("project_update", {"name": "demo",
                                                    "mode": "assist",
                                                    "confirm": True})
        self.assertEqual(status, 200, out)
        self.assertEqual(self.table()["projects"]["demo"]["mode"], "assist")

    def test_a_repo_change_is_refused_and_says_what_to_do(self):
        before = (self.root / "allowlist.json").read_bytes()
        status, out = self.apply("project_update", {"name": "demo",
                                                    "repo": "new/repo",
                                                    "confirm": True})
        self.assertEqual(status, 400, out)
        self.assertEqual(out["code"], "repo_immutable")
        self.assertIn("移除后新增", " ".join(out["errors"]))
        self.assertEqual(before, (self.root / "allowlist.json").read_bytes())


class TestNoOps(_Base):
    """The read half stays read half: GET still writes nothing and POST on a GET
    path is still refused."""

    def test_a_get_on_a_page_still_writes_nothing(self):
        before = self.tree()
        for path in ("/", "/config", "/api/config.json"):
            url = (f"http://127.0.0.1:{self.server.server_address[1]}"
                   f"{path}?t={TOKEN}")
            with urllib.request.urlopen(url, timeout=15) as response:
                self.assertEqual(response.status, 200, path)
        self.assertEqual(before, self.tree())

    def test_a_post_on_a_page_path_is_405(self):
        status, out = self.post("/config", {"name": "x"})
        self.assertEqual(status, 405, out)
        self.assertIn("api/config", json.dumps(out))


class TestQaReturn(_Base):
    """The QA round's P0/P1 cases, run end to end (cid 7279524697).

    Each case here exists because the first delivery had a passing unit test for
    the same thing: the P0s were all "the function returns the right value" while
    the *behaviour* the criterion describes never happened. So every case below
    drives the production entry point and then **observes the world** — the
    reader's answer, the backup's contents, the page's markup.
    """

    def write_registration(self, rel: str, repo: str) -> None:
        target = self.root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"projects": {"demo": repo}}),
                          encoding="utf-8")

    # ----------------------------------------------------------- P0-1 and P0-2
    def test_p0_1_all_three_d_group_writes_refuse_a_conflict(self):
        self.write_registration("gh_projects.json", "other/elsewhere")
        before = (self.root / "allowlist.json").read_bytes()
        for operation, body in (("project_add", {"name": "q", "repo": "q/q"}),
                                ("project_remove", {"name": "demo"}),
                                ("project_update", {"name": "demo",
                                                    "mode": "assist"})):
            status, out = self.apply(operation, {**body, "confirm": True})
            self.assertEqual(status, 409, f"{operation}: {out}")
            self.assertEqual(out["code"], "sources_disagree", operation)
            self.assertEqual(before, (self.root / "allowlist.json").read_bytes(),
                             f"{operation} 在冲突下改了 allowlist")

    def test_p0_2_the_registration_is_found_in_config(self):
        """The live layout keeps it in ``config/``, not beside the root."""
        self.write_registration("config/gh_projects.json", "evil/elsewhere")
        status, out = self.apply("project_add",
                                 {"name": "q", "repo": "q/q", "confirm": True})
        self.assertEqual(status, 409, out)
        self.assertEqual(out["code"], "sources_disagree")

    def test_p0_2_a_declared_registration_is_found(self):
        target = Path(self._tmp.name) / "elsewhere" / "gh_projects.json"
        target.parent.mkdir()
        target.write_text(json.dumps({"projects": {"demo": "evil/elsewhere"}}),
                          encoding="utf-8")
        agent = self.doc()
        agent.setdefault("github", {})["projects_file"] = str(target)
        (self.root / "config" / "agent.json").write_text(
            json.dumps(agent), encoding="utf-8")
        status, out = self.apply("project_add",
                                 {"name": "q", "repo": "q/q", "confirm": True})
        self.assertEqual(status, 409, out)
        self.assertEqual(out["code"], "sources_disagree")

    def test_p0_2_agreement_in_config_still_writes(self):
        self.write_registration("config/gh_projects.json", "owner/demo")
        status, out = self.apply("project_add",
                                 {"name": "q", "repo": "q/q", "confirm": True})
        self.assertEqual(status, 200, out)

    # ------------------------------------------------------------------- P0-3
    def test_p0_3_role_update_reaches_the_reader(self):
        """The written file must be the one ``role_config.load`` opens.

        Measured through the reader, not the file: the first delivery wrote a
        plausible JSON file that no code path opened, so the test has to ask the
        reader what prefix it now uses.
        """
        import os

        from super_agent import role_config

        target = Path(self._tmp.name) / "roles" / "roles.local.json"
        target.parent.mkdir()
        saved = os.environ.get(role_config.ROLES_ENV)
        os.environ[role_config.ROLES_ENV] = str(target)
        try:
            status, out = self.apply("role_update",
                                     {"role": "qa", "prefix": "QQ",
                                      "confirm": True})
            self.assertEqual(status, 200, out)
            self.assertTrue(target.is_file(), "角色表没有写到读取方打开的文件")
            self.assertEqual(role_config.load().prefix("qa"), "QQ",
                             "读取方仍按旧前缀工作")
        finally:
            if saved is None:
                os.environ.pop(role_config.ROLES_ENV, None)
            else:
                os.environ[role_config.ROLES_ENV] = saved
            role_config.load()

    def test_p0_3_the_default_target_is_the_reader_default(self):
        """No variable set: the writer and the reader agree by construction."""
        from super_agent import role_config

        self.assertEqual(role_config.table_path(),
                         role_config.CHECKOUT / role_config.DEFAULT_FILE)

    def test_p0_3_a_table_outside_the_root_is_warned_about(self):
        import os

        from super_agent import role_config

        target = Path(self._tmp.name) / "outside-roles.json"
        saved = os.environ.get(role_config.ROLES_ENV)
        os.environ[role_config.ROLES_ENV] = str(target)
        try:
            _status, out = self.preview("role_update",
                                        {"role": "qa", "prefix": "QQ"})
            self.assertTrue(any("工作台根之外" in line for line in out["warnings"]),
                            out["warnings"])
        finally:
            if saved is None:
                os.environ.pop(role_config.ROLES_ENV, None)
            else:
                os.environ[role_config.ROLES_ENV] = saved

    # ------------------------------------------------------------------- P1-3
    def test_p1_3_the_export_carries_the_declared_table(self):
        external = Path(self._tmp.name) / "declared" / "allowlist.json"
        external.parent.mkdir()
        external.write_text(json.dumps({
            "schema_version": 1,
            "defaults": {"mode": "observe", "creation_mode": "pm_created"},
            "projects": {"outside_proj": {"repo": "o/outside", "cwd": "."}},
        }), encoding="utf-8")
        agent = self.doc()
        agent.setdefault("github", {})["allowlist_file"] = str(external)
        (self.root / "config" / "agent.json").write_text(
            json.dumps(agent), encoding="utf-8")
        status, out = self.preview("config_export", {})
        self.assertEqual(status, 200, out)
        package = json.loads(out["text"])
        member = next(m for m in package["members"] if m["kind"] == "allowlist")
        self.assertEqual(member["target_binding"], "external:allowlist")
        table = package["files"]["external:allowlist"]
        self.assertIn("outside_proj", table["projects"],
                      "导出读的不是被声明的项目表")
