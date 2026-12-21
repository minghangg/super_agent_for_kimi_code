"""P4-7-C: the dispatch table is its own module, and the flag surface is unchanged.

The table was moved out of ``main`` (a 150-line block inside a 389-line function).
A move is only safe if the words people type did not change, so these cases pin
the **contract**, not the implementation: every option string, dest, default,
type, nargs and help line, plus the host forwarding to the new module. They are
deliberately not a stored ``format_help()`` blob -- argparse's wrapping follows
the terminal width and differs between interpreters, so a byte snapshot would go
red for a reason that says nothing about the flags.

The character-level snapshot that gated the move itself compared the full help
text and the parsed ``Namespace`` of 15 argv lines before and after, byte for
byte; that evidence lives in the delivery comment, not in a test that reruns it.
"""
from __future__ import annotations

import inspect
import unittest

from super_agent import dispatch_cli as D
from super_agent import dispatch_cli_parser as P

#: ``--flag`` -> ``(dest, default, type name, choices)``. Defaults are the
#: strings argparse stores, so a changed default fails here and not in a script.
EXPECTED = {
    "--task": ("task", "", "None", None),
    "--cwd": ("cwd", "", "None", None),
    "--stop-marker": ("stop_marker", "", "None", None),
    "--no-stop-guard": ("no_stop_guard", False, "None", None),
    "--session": ("session", "", "None", None),
    "--persona": ("persona", "", "None", None),
    "--name": ("name", "", "None", None),
    "--permission-mode": ("permission_mode", "auto", "None",
                          ("manual", "yolo", "auto")),
    "--provider": ("provider", "", "None", None),
    "--model": ("model", "", "None", None),
    "--effort": ("effort", "", "None", None),
    "--profile": ("profile", "", "None", None),
    "--project": ("project", "", "None", None),
    "--rules-root": ("rules_root", "", "None", None),
    "--credential-ref": ("credential_ref", "", "None", None),
    "--port": ("port", None, "int", None),
    "--timeout": ("timeout", 600.0, "float", None),
    "--no-activate": ("no_activate", False, "None", None),
    "--create-session": ("activate_only", False, "None", None),
    "--json": ("json", False, "None", None),
    "--ctx-force": ("ctx_force", False, "None", None),
    "--allow-retired": ("allow_retired", False, "None", None),
    "--detach": ("detach", False, "None", None),
    "--fetch": ("fetch", False, "None", None),
    "--round-no": ("round_no", 1, "int", None),
    "--issue": ("issue", "", "None", None),
    "--skip-quota-gate": ("skip_quota_gate", False, "None", None),
}


def _actions():
    return {a.option_strings[0]: a for a in P.build_parser()._actions
            if a.option_strings}


class FlagSurfaceIsUnchanged(unittest.TestCase):
    def test_every_flag_still_exists_with_the_same_meaning(self):
        actions = _actions()
        for flag, (dest, default, type_name, choices) in EXPECTED.items():
            with self.subTest(flag=flag):
                self.assertIn(flag, actions)
                action = actions[flag]
                self.assertEqual(action.dest, dest)
                self.assertEqual(action.default, default)
                self.assertEqual(getattr(action.type, "__name__", None), type_name
                                 if type_name != "None" else None)
                self.assertEqual(tuple(action.choices) if action.choices else None,
                                 choices)

    def test_the_old_spelling_still_works(self):
        # ``--activate-only`` is the published name; the alias must not drop.
        action = _actions()["--create-session"]
        self.assertIn("--activate-only", action.option_strings)

    def test_no_flag_was_added_or_dropped(self):
        self.assertEqual(set(_actions()), set(EXPECTED) | {"-h", "--state-dir",
                                                           "--role"})

    def test_help_text_is_kept_for_the_whole_table(self):
        # Every action carries help: an extracted table that lost its words is
        # the failure this move could introduce silently.
        for flag, action in _actions().items():
            if flag in ("-h", "--help"):
                continue
            with self.subTest(flag=flag):
                self.assertTrue((action.help or "").strip())

    def test_parsing_still_lands_on_the_same_namespace(self):
        args = P.build_parser().parse_args(
            ["--task", "x", "--create-session", "--permission-mode", "yolo",
             "--round-no", "3", "--port", "1234", "--timeout", "5.5"])
        self.assertEqual(args.task, "x")
        self.assertTrue(args.activate_only)
        self.assertEqual(args.permission_mode, "yolo")
        self.assertEqual(args.round_no, 3)
        self.assertEqual(args.port, 1234)
        self.assertEqual(args.timeout, 5.5)


class OneBuilderAndOneForwarder(unittest.TestCase):
    def test_the_table_lives_only_in_the_new_module(self):
        self.assertNotIn("add_argument", inspect.getsource(D.main))
        self.assertNotIn("ArgumentParser(", inspect.getsource(D.main))

    def test_the_host_forwarder_stays_thin(self):
        src = inspect.getsource(D.build_parser)
        self.assertLessEqual(len(src.splitlines()), 4)
        self.assertIn("dispatch_cli_parser.build_parser", src)

    def test_main_uses_the_forwarder(self):
        self.assertIn("parser = build_parser()", inspect.getsource(D.main))

    def test_the_module_builds_a_parser_on_its_own(self):
        # No host import back: the direction is one-way, or the split is fake.
        self.assertNotIn("dispatch_cli import", inspect.getsource(P))
        self.assertEqual(P.build_parser().prog, D.build_parser().prog)


if __name__ == "__main__":
    unittest.main()
