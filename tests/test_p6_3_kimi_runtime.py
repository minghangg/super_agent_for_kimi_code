"""P6-3: ``kimi_code`` is a registered runtime, wrapping the existing functions.

The claims this file pins:

1. ``RUNTIME_NAMES`` starts with the real implementation, and ``check_runtime``
   answers about a live object instead of an empty registry;
2. each of the eight verbs calls the function it claims to wrap - the mapping in
   the module docstring is the test's expectation, and a stub transport proves
   no HTTP is issued;
3. failure is loud: a create without a sid, a steer with no active turn, an
   abort that stops nothing, a profile with no axis;
4. a project's ``agent_runtime`` travels in the spec and in the child config;
5. no Kimi URL is assembled outside the known entry points (a source scan).

Run: ``python -m pytest tests/test_p6_3_kimi_runtime.py -q``
"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import dispatch_cli, runtimes
from super_agent import project_process as pp
from super_agent.launcher_parts.backends import UnsupportedCapability
from super_agent.project_spec import ProjectSpec
from super_agent.runtimes.kimi_code import KimiCodeRuntime


def _runtime() -> KimiCodeRuntime:
    return KimiCodeRuntime(base="http://stub", token="t")


class TestRegistration(unittest.TestCase):
    def test_kimi_code_is_the_first_registered_runtime(self):
        names = list(runtimes.RUNTIME_NAMES)
        self.assertEqual(names[0], "kimi_code")
        self.assertIs(runtimes.RUNTIME_NAMES["kimi_code"], KimiCodeRuntime)

    def test_the_default_is_kimi_code(self):
        self.assertEqual(runtimes.DEFAULT_RUNTIME, "kimi_code")

    def test_check_runtime_answers_about_a_live_object(self):
        self.assertEqual(runtimes.check_runtime(_runtime()), [])

    def test_build_runtime_returns_the_registered_class(self):
        self.assertIsInstance(runtimes.build_runtime(), KimiCodeRuntime)

    def test_an_unknown_runtime_is_refused_not_swapped(self):
        with self.assertRaises(UnsupportedCapability) as caught:
            runtimes.build_runtime("claude")
        self.assertEqual(caught.exception.capability, "agent_runtime")

    def test_a_test_can_stand_in_a_runtime(self):
        class Fake:
            pass

        runtimes.register("fake", Fake)
        try:
            self.assertIsInstance(runtimes.build_runtime("fake"), Fake)
        finally:
            runtimes.RUNTIME_NAMES.pop("fake", None)


class TestEightVerbsWrap(unittest.TestCase):
    """Each verb calls exactly the function the mapping table names."""

    def test_start_session_calls_create_session(self):
        rt = _runtime()
        with mock.patch.object(dispatch_cli, "create_session",
                               return_value="session_1") as created:
            self.assertEqual(rt.start_session("wk-x", cwd="D:/p"), "session_1")
        created.assert_called_once_with("http://stub", "t", "D:/p", "wk-x")

    def test_start_session_with_a_prompt_sends_the_first_turn(self):
        rt = _runtime()
        with (mock.patch.object(dispatch_cli, "create_session",
                                return_value="session_1"),
              mock.patch.object(KimiCodeRuntime, "send") as sent):
            rt.start_session("wk-x", cwd="D:/p", prompt="hello")
        sent.assert_called_once_with("session_1", "hello")

    def test_a_create_without_a_sid_raises(self):
        rt = _runtime()
        with (mock.patch.object(dispatch_cli, "create_session", return_value=""),
              self.assertRaises(RuntimeError)):
            rt.start_session("wk-x", cwd="D:/p")

    def test_send_submits_and_awaits_the_start(self):
        rt = _runtime()
        with (mock.patch.object(dispatch_cli, "current_ordinal", return_value=4),
              mock.patch.object(dispatch_cli, "submit_prompt",
                                return_value=("p1", "queued")),
              mock.patch.object(dispatch_cli, "await_turn_start",
                                return_value=5) as waited):
            rt.send("s", "text")
        waited.assert_called_once()
        self.assertEqual(waited.call_args.args[3], 4, "没有取提交前的基线")

    def test_send_refuses_a_rejected_prompt(self):
        rt = _runtime()
        with (mock.patch.object(dispatch_cli, "current_ordinal", return_value=0),
              mock.patch.object(dispatch_cli, "submit_prompt",
                                return_value=("", "blocked")),
              self.assertRaises(RuntimeError)):
            rt.send("s", "text")

    def test_wait_returns_the_dict(self):
        rt = _runtime()
        with mock.patch.object(dispatch_cli, "wait_rounds",
                               return_value={"outcome": "ok", "timed_out": False}):
            self.assertEqual(rt.wait("s", timeout_s=5)["outcome"], "ok")

    def test_a_wait_timeout_is_a_result_not_an_exception(self):
        rt = _runtime()
        with mock.patch.object(
                dispatch_cli, "wait_rounds",
                side_effect=dispatch_cli.DispatchError("timed out after 5s")):
            out = rt.wait("s", timeout_s=5)
        self.assertTrue(out["timed_out"])
        self.assertIn("timed out", out["error"])

    def test_a_wait_error_that_is_not_a_timeout_raises(self):
        rt = _runtime()
        with (mock.patch.object(dispatch_cli, "wait_rounds",
                                side_effect=dispatch_cli.DispatchError("boom")),
              self.assertRaises(dispatch_cli.DispatchError)):
            rt.wait("s", timeout_s=5)

    def test_steer_calls_direct_steer(self):
        from super_agent import direct

        rt = _runtime()
        with mock.patch.object(direct, "steer", return_value=(True, {})) as sent:
            rt.steer("s", "more")
        sent.assert_called_once_with("s", "more")

    def test_steer_failure_raises(self):
        from super_agent import direct

        rt = _runtime()
        with (mock.patch.object(direct, "steer",
                                return_value=(False, {"err": "no active turn"})),
              self.assertRaises(RuntimeError)):
            rt.steer("s", "more")

    def test_abort_calls_cancel_session(self):
        from super_agent import direct

        rt = _runtime()
        with mock.patch.object(direct, "cancel_session",
                               return_value=(True, {})) as stopped:
            rt.abort("s")
        stopped.assert_called_once_with("s")

    def test_abort_that_stops_nothing_raises(self):
        from super_agent import direct

        rt = _runtime()
        with (mock.patch.object(direct, "cancel_session", return_value=(False, {})),
              self.assertRaises(RuntimeError)):
            rt.abort("s")

    def test_archive_calls_archive_session(self):
        from super_agent import direct

        rt = _runtime()
        with mock.patch.object(direct, "archive_session",
                               return_value=(True, {})) as archived:
            rt.archive("s")
        archived.assert_called_once_with("s")

    def test_archive_not_confirmed_raises(self):
        from super_agent import direct

        rt = _runtime()
        with (mock.patch.object(direct, "archive_session", return_value=(False, {})),
              self.assertRaises(RuntimeError)):
            rt.archive("s")

    def test_status_returns_direct_status(self):
        from super_agent import direct

        rt = _runtime()
        with mock.patch.object(direct, "status",
                               return_value={"busy": False, "archived": False}):
            self.assertFalse(rt.status("s")["busy"])

    def test_status_with_no_answer_raises(self):
        from super_agent import direct

        rt = _runtime()
        with (mock.patch.object(direct, "status", return_value={}),
              self.assertRaises(RuntimeError)):
            rt.status("s")

    def test_profile_passes_only_the_axes_given(self):
        rt = _runtime()
        with mock.patch.object(dispatch_cli, "apply_profile",
                               return_value={"model": "m"}) as applied:
            rt.profile("s", model="m")
        self.assertEqual(applied.call_args.args[3], {"model": "m"})

    def test_profile_with_no_axis_is_refused(self):
        rt = _runtime()
        with self.assertRaises(ValueError):
            rt.profile("s")


class TestNoHttpIsAssembledHere(unittest.TestCase):
    """The wrapper must not build a Kimi URL of its own."""

    def test_the_module_has_no_url_literal(self):
        """Code only: the docstring may *name* the path it refuses to build."""
        import ast

        from super_agent.runtimes import kimi_code

        tree = ast.parse(Path(kimi_code.__file__).read_text(encoding="utf-8"))
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                                 ast.AsyncFunctionDef)) and node.body:
                first = node.body[0]
                if (isinstance(first, ast.Expr)
                        and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)):
                    docstrings.add(id(first.value))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant)
                    and isinstance(node.value, str)) or id(node) in docstrings:
                continue
            for needle in ("http://127.0.0.1", "/api/v1", "Bearer"):
                self.assertNotIn(needle, node.value)

    def test_the_runtime_never_imports_an_http_client(self):
        source = Path("super_agent/runtimes/kimi_code.py").read_text(
            encoding="utf-8")
        for name in ("aiohttp", "urllib", "requests"):
            self.assertNotIn(name, source)

    def test_the_capability_list_matches_the_protocol(self):
        from super_agent.runtimes import kimi_code

        self.assertEqual(set(kimi_code.CAPABILITIES), set(runtimes.RUNTIME_METHODS))
        self.assertEqual(set(runtimes.build_runtime().capabilities),
                         set(runtimes.RUNTIME_METHODS))


class TestProjectRuntimeField(unittest.TestCase):
    def test_the_spec_defaults_to_kimi_code(self):
        spec = ProjectSpec(key="a", repo="o/a", cwd=Path("D:/x"), rules_root=None)
        self.assertEqual(spec.agent_runtime, "kimi_code")
        self.assertEqual(spec.to_manifest()["agent_runtime"], "kimi_code")

    def test_the_field_travels_into_the_child_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").mkdir()
            spec = ProjectSpec(key="a", repo="o/a", cwd=root / "a",
                               rules_root=None, agent_runtime="claude")
            cfg = pp.build_child_config(spec, root / "runtime")
        self.assertEqual(cfg[pp.PROCESS_META_KEY]["agent_runtime"], "claude")

    def test_an_spec_file_can_name_the_runtime(self):
        spec = pp.spec_from_manifest({"key": "a", "repo": "o/a", "cwd": "D:/x",
                                      "agent_runtime": "claude"})
        self.assertEqual(spec.agent_runtime, "claude")

    def test_a_manifest_without_the_field_reads_the_default(self):
        spec = pp.spec_from_manifest({"key": "a", "repo": "o/a", "cwd": "D:/x"})
        self.assertEqual(spec.agent_runtime, "kimi_code")

    def test_the_child_config_reaches_the_registry(self):
        """The runtime a project names is the one ``build_runtime`` returns."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").mkdir()
            spec = ProjectSpec(key="a", repo="o/a", cwd=root / "a", rules_root=None)
            cfg = pp.build_child_config(spec, root / "runtime")
        name = cfg[pp.PROCESS_META_KEY]["agent_runtime"]
        self.assertIsInstance(runtimes.build_runtime(name), KimiCodeRuntime)


class TestEngineSpelling(unittest.TestCase):
    """Engine/PM must not spell a Kimi URL; the wrapper is where it stays."""

    URL = re.compile(r"https?://[^\s\"']*(?:127\.0\.0\.1|api\.kimi)[^\s\"']*")

    def test_engine_files_do_not_assemble_a_kimi_url(self):
        hits = []
        for path in (Path("super_agent/engine.py"), *Path(
                "super_agent/engine_parts").glob("*.py")):
            for number, line in enumerate(
                    path.read_text(encoding="utf-8").splitlines(), 1):
                code = line.split("#", 1)[0]
                if self.URL.search(code):
                    hits.append(f"{path}:{number}")
        self.assertEqual(hits, [], "Engine 直接拼了 Kimi URL")


if __name__ == "__main__":
    unittest.main()
