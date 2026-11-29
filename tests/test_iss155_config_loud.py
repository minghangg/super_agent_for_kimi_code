"""The run path must say why a round can do nothing (#155 S1-S5).

``doctor`` always knew these four shapes and the run path knew none of them, so
``once`` printed ``rc=0`` and a summary line that was indistinguishable between
"three ways of being misconfigured" and "there was nothing to do today". Each
case here is one of the four, plus the fifth (a per-project ``cwd`` that does
not exist) proved on the way, and each asserts the thing a reader would use:
the exit code, and the one line that says what to fix.

The last class pins the other half of the contract: with a normal
configuration the summary line is byte-identical to what it was before, because
the fix is "be loud when broken", not "be louder always".

Run: ``python -m pytest tests/test_iss155_config_loud.py -q``
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import cli, launcher, run_guard
from super_agent.allowlist import ProjectAllowlist
from super_agent.config import ConfigError
from super_agent.store import Store

SUMMARY_PREFIX = "mode=observe issues=0 new_comments=0 processed=0"


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self._saved = {name: os.environ.get(name)
                       for name in ("SAFKC_WORKBENCH", "SAFKC_AGENT_CONFIG")}
        # An explicit workbench root keeps the root rule out of every case that
        # is not about it; ``$SAFKC_AGENT_CONFIG`` pinned at a file that cannot
        # exist keeps a laptop's private layer out of the run (see conftest).
        os.environ["SAFKC_WORKBENCH"] = str(self.root / "wb")
        os.environ["SAFKC_AGENT_CONFIG"] = str(self.root / "no-agent.json")

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def write(self, name: str, doc) -> Path:
        path = self.root / name
        path.write_text(json.dumps(doc), encoding="utf-8")
        return path

    def once(self, allow: Path | str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["once", "--source", "none", "--session-api", "none",
                             "--state-dir", str(self.state),
                             "--allowlist", str(allow)])
        return code, out.getvalue() + err.getvalue()


class MissingAllowlist(Base):
    """S1: the file does not exist — nothing is allowed, and that is fatal."""

    def test_non_zero_exit_and_the_path_is_named(self) -> None:
        ghost = self.root / "ghost.json"
        code, text = self.once(ghost)
        self.assertEqual(code, 2, text)
        self.assertIn("config refused", text)
        self.assertIn("ghost.json", text)
        self.assertNotIn(SUMMARY_PREFIX, text,
                         "a refused run must not print a successful summary")

    def test_it_does_not_speak_the_doctor_word_for_it(self) -> None:
        # The run path has its own sentence and its own code; ``doctor`` keeps
        # reporting ``config-bad`` in its own column (unchanged by #155).
        code, text = self.once(self.root / "ghost.json")
        self.assertEqual(code, 2, text)
        self.assertNotIn("config-bad", text)


class BrokenAllowlist(Base):
    """S2: the file parses but does not validate."""

    def test_missing_schema_version_is_fatal(self) -> None:
        bad = self.write("bad.json", {"foo": 1})
        code, text = self.once(bad)
        self.assertEqual(code, 2, text)
        self.assertIn("schema_version must be 1", text)

    def test_unknown_action_is_fatal_and_names_the_project(self) -> None:
        bad = self.write("bad2.json", {
            "schema_version": 1,
            "projects": {"demo": {"repo": "owner/demo", "cwd": ".",
                                  "actions": ["nope"]}}})
        code, text = self.once(bad)
        self.assertEqual(code, 2, text)
        self.assertIn("demo", text)
        self.assertIn("unknown action", text)


class EmptyAllowlist(Base):
    """S3: legal but empty — a WARN, never a failure.

    README states an empty table is valid and means "allow zero projects", so
    turning it into rc≠0 would contradict the documented meaning. What was
    missing is the sentence, not the exit code.
    """

    def test_warns_zero_projects_and_still_exits_zero(self) -> None:
        empty = self.write("empty.json", {"schema_version": 1, "projects": {}})
        code, text = self.once(empty)
        self.assertEqual(code, 0, text)
        self.assertIn("零项目", text)
        self.assertIn("没有任何项目被允许调度", text)
        self.assertIn(SUMMARY_PREFIX, text)

    def test_overlay_only_project_does_not_count_as_configured(self) -> None:
        """A project the tracked file does not define is not merged in.

        ``summary()`` reports no error for this shape, so "zero projects" is
        the only honest reading — and it must still be said out loud.
        """
        empty = self.write("empty2.json", {"schema_version": 1, "projects": {}})
        empty.with_name("empty2.local.json").write_text(json.dumps({
            "projects": {"demo": {"repo": "owner/demo", "cwd": "."}}}),
            encoding="utf-8")
        code, text = self.once(empty)
        self.assertEqual(code, 0, text)
        self.assertIn("零项目", text)


class InferredWorkbenchRoot(Base):
    """S4: a root found by inference is announced by ``once`` too.

    ``inspect`` already said it. The run path wrote into the guessed directory
    without a word, and the guess depends on the current directory — so the
    same command in two places wrote two roots, both silently.
    """

    def workbench(self) -> Path:
        root = self.root / "wb_inferred"
        (root / "config").mkdir(parents=True)
        (root / "data").mkdir()
        (root / "config" / "agent.json").write_text(
            json.dumps({"paths": {"state_dir": "data"}}), encoding="utf-8")
        (root / "data" / "events.jsonl").write_text("", encoding="utf-8")
        (root / "allow.json").write_text(json.dumps({
            "schema_version": 1,
            "projects": {"demo": {"repo": "owner/demo", "cwd": "."}}}),
            encoding="utf-8")
        return root

    def test_once_warns_with_the_same_sentence_inspect_prints(self) -> None:
        root = self.workbench()
        os.environ.pop("SAFKC_WORKBENCH", None)
        os.environ["SAFKC_AGENT_CONFIG"] = str(root / "config" / "agent.json")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["once", "--source", "none", "--session-api", "none",
                             "--allowlist", str(root / "allow.json")])
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, 0, text)
        self.assertIn("工作台根是反推得到的", text)
        self.assertIn(str(root), text)

    def test_an_explicit_root_stays_silent_about_the_root(self) -> None:
        # The same workbench, now named: the warning is about the *guess*, so
        # naming the root must remove it and nothing else.
        root = self.workbench()
        os.environ["SAFKC_WORKBENCH"] = str(root)
        code, text = self.once(root / "allow.json")
        self.assertEqual(code, 0, text)
        self.assertNotIn("反推", text)

    def test_an_isolated_state_dir_cannot_silence_it(self) -> None:
        """The S4 regression supervisor caught (cid 7261087437).

        ``--state-dir`` names where *this run* writes. S4 is about the
        **deployment**: "this workbench was not declared, so its root was
        guessed". Inferring from ``store.root`` made the warning disappear
        exactly when a run used an isolated state dir — the shape every
        reproductions script and every operator uses, and the shape the first
        two attempts at this fix missed because their fixtures happened to put
        the evidence at the state dir itself.
        """
        root = self.workbench()
        os.environ.pop("SAFKC_WORKBENCH", None)
        os.environ["SAFKC_AGENT_CONFIG"] = str(root / "config" / "agent.json")
        # An isolated state dir with no ``events.jsonl`` and no marker: nothing
        # to infer from there, which is the whole point.
        isolated = self.root / "isolated_state"
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["once", "--source", "none", "--session-api", "none",
                             "--state-dir", str(isolated),
                             "--allowlist", str(root / "allow.json")])
        text = out.getvalue() + err.getvalue()
        self.assertEqual(code, 0, text)
        self.assertIn("工作台根是反推得到的", text)
        self.assertIn(str(root), text)

    def test_once_and_inspect_print_the_same_line(self) -> None:
        """Same sentence, same root — the口径 the issue asks for.

        Comparing the two outputs is the only check that answers "轮口径一致"
        rather than "both printed something". ``inspect`` renders to stdout and
        ``once`` to stderr, so both streams are joined before the comparison.
        """
        root = self.workbench()
        os.environ.pop("SAFKC_WORKBENCH", None)
        os.environ["SAFKC_AGENT_CONFIG"] = str(root / "config" / "agent.json")

        def capture(argv: list[str]) -> str:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                cli.main(argv)
            return out.getvalue() + err.getvalue()

        inspect_text = capture(["inspect"])
        once_text = capture(["once", "--source", "none", "--session-api", "none",
                             "--state-dir", str(self.root / "isolated2"),
                             "--allowlist", str(root / "allow.json")])
        sentence = f"工作台根是反推得到的（{root}）"
        self.assertIn(sentence, inspect_text)
        self.assertIn(sentence, once_text)


class ProjectCwdMissing(Base):
    """S5: one project's ``cwd`` does not exist — reported per project.

    ``validate`` only checks that ``cwd`` is a non-empty string, and ``doctor``
    reported the whole file as ``allowlist ok``. The engine never reads ``cwd``
    during a round (``dispatch_cli --cwd`` does), so this is a WARN: refusing a
    whole deployment over a row the round does not use would trade a silent
    fault for a loud false one.
    """

    def test_the_broken_project_is_named_and_the_run_still_works(self) -> None:
        allow = self.write("rows.json", {
            "schema_version": 1,
            "projects": {
                "demo": {"repo": "owner/demo", "cwd": str(self.root / "gone")},
                "fine": {"repo": "owner/fine", "cwd": str(self.root)}}})
        code, text = self.once(allow)
        self.assertEqual(code, 0, text)
        self.assertIn("'demo'", text)
        self.assertIn("cwd 不存在", text)
        self.assertNotIn("'fine'", text, "only the broken row is reported")


class NormalOutputUnchanged(Base):
    """A working configuration says nothing new — that is the other half."""

    def test_summary_line_and_stderr_stay_byte_identical(self) -> None:
        allow = self.write("good.json", {
            "schema_version": 1,
            "projects": {"demo": {"repo": "owner/demo", "cwd": str(self.root)}}})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["once", "--source", "none", "--session-api", "none",
                             "--state-dir", str(self.state),
                             "--allowlist", str(allow)])
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(out.getvalue(),
                         "mode=observe issues=0 new_comments=0 processed=0 "
                         "needs_person=0 external_actions=0\n")
        self.assertEqual(err.getvalue(), "")

    def test_no_allowlist_configured_is_not_a_finding(self) -> None:
        # The historical "no project gate at all" shape stays silent: it is not
        # a misconfiguration, and warning about it would fire on every test run
        # and every minimal deployment.
        self.assertEqual(run_guard.preflight.__module__, "super_agent.run_guard")
        report = run_guard._screen(type("E", (), {"projects": None})(),
                                   Store(self.state))
        self.assertEqual(report, {"fatal": [], "warnings": []})


class ExitCodeMatchesDoctor(Base):
    """The two entry points agree on *what* is wrong, and differ on severity.

    ``doctor`` reports the same broken file as ``config-bad`` and rc=1; the run
    path refuses with rc=2 because 2 is this CLI's "bad arguments/configuration"
    code and ``doctor``'s 1 is "a check failed". Both are non-zero, which is the
    only thing a script needs from either.
    """

    def test_doctor_still_reports_config_bad_for_the_same_file(self) -> None:
        bad = self.write("bad3.json", {"foo": 1})
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(["doctor", "--source", "none", "--allowlist", str(bad),
                           "--state-dir", str(self.state)])
        text = out.getvalue() + err.getvalue()
        self.assertEqual(rc, 1, text)
        self.assertIn("config-bad", text)
        self.assertIn("result: fail", text)


class LauncherRefusesAStopBeforeItStarts(Base):
    """The resident entry must refuse too, as an exception in its factory."""

    def test_fatal_allowlist_raises_the_config_family(self) -> None:
        bad = self.write("bad4.json", {"schema_version": 1, "projects": 5})
        gate = ProjectAllowlist(bad)
        engine = type("E", (), {"projects": gate})()
        with self.assertRaises(ConfigError) as ctx:
            run_guard.preflight_or_raise(engine, Store(self.state))
        self.assertIn("allowlist", str(ctx.exception))

    def test_the_launcher_factory_refuses_before_startup_runs(self) -> None:
        """Ordering, not just presence: the refusal comes before ``startup()``.

        A launcher that recovered the outbox first would have replayed
        ``prepared`` actions (each a POST) for a deployment whose allowlist
        cannot allow anything — the same ordering mistake the cursor gate
        already avoids, one layer earlier.
        """
        bad = self.write("bad5.json", {"schema_version": 1, "projects": 5})
        cfg, store = cli._build(type("A", (), {
            "config": None, "state_dir": str(self.state), "mode": "observe",
            "role": None, "source": "none", "allowlist": str(bad)})())
        calls: list[str] = []

        real_engine = cli._engine

        def spy_engine(*a, **kw):
            engine = real_engine(*a, **kw)
            engine.startup = lambda *a, **kw: calls.append("startup")
            return engine

        with contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.object(cli, "_engine", spy_engine), \
                self.assertRaises(ConfigError):
            launcher.build_engine_component(cfg, store)
        self.assertEqual(calls, [], "no leg may start on a refused config")


class LauncherSeesTheSameInferredRoot(Base):
    """The resident entry gets S4 from the deployment too, not from its store.

    ``launcher run`` writes into whatever store it was handed, and that store's
    root used to be what the inference read. A launcher whose state dir is
    elsewhere therefore stayed silent about a guessed workbench — for as long as
    it ran, which is the worst place for a silent fault.
    """

    def test_preflight_or_raise_reports_the_deployment_root(self) -> None:
        root = self.root / "wb_launcher"
        (root / "config").mkdir(parents=True)
        (root / "data").mkdir()
        (root / "config" / "agent.json").write_text(
            json.dumps({"paths": {"state_dir": "data"}}), encoding="utf-8")
        (root / "data" / "events.jsonl").write_text("", encoding="utf-8")
        os.environ.pop("SAFKC_WORKBENCH", None)
        os.environ["SAFKC_AGENT_CONFIG"] = str(root / "config" / "agent.json")
        allow = self.write("ok_launcher.json", {
            "schema_version": 1,
            "projects": {"demo": {"repo": "owner/demo", "cwd": "."}}})
        engine = type("E", (), {"projects": ProjectAllowlist(allow)})()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            run_guard.preflight_or_raise(engine, Store(self.root / "other_state"))
        self.assertIn("工作台根是反推得到的", err.getvalue())
        self.assertIn(str(root), err.getvalue())
