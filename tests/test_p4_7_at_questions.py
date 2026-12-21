"""Public-context tests for AT question filing and answer read-back."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from super_agent import at_serve
from super_agent.engine_parts import at_questions as questions

THREAD = "owner/demo#7"
NOW = "2026-12-09T00:00:00+00:00"


class Store:
    def __init__(self, root):
        self.root = root
        self.events = []

    def log_event(self, row):
        self.events.append(row)


def context(store, **changes):
    values = {
        "store": store, "cfg": {},
        "at_sid": lambda thread: "session_at",
        "binding_keys": lambda thread: [thread],
        "now": lambda: NOW,
    }
    values.update(changes)
    return questions.AtQuestionContext(**values)


class FileSafely(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_success_uses_the_thread_binding_and_returns_the_link(self):
        with mock.patch.object(questions, "file_question", return_value="url") as filed:
            result = questions.file_safely(
                context(self.store), THREAD, 7, 91, {"line": "question"})
        self.assertEqual(result, "url")
        self.assertEqual(filed.call_args.kwargs["at_sid"], "session_at")
        self.assertEqual(filed.call_args.kwargs["binding_keys"], [THREAD])
        self.assertEqual(self.store.events, [])

    def test_oserror_is_logged_and_returns_no_link(self):
        with mock.patch.object(questions, "file_question",
                               side_effect=OSError("disk full")):
            result = questions.file_safely(
                context(self.store), THREAD, 7, 91, {})
        self.assertEqual(result, "")
        self.assertEqual(self.store.events, [{
            "type": "at.question_unfiled", "at": NOW, "thread": THREAD,
            "comment_id": 91, "detail": "OSError: disk full"}])


class Answered(unittest.TestCase):
    def test_only_matching_submitted_record_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "atserve" / "questions"
            directory.mkdir(parents=True)
            (directory / "one.json").write_text("{}", encoding="utf-8")
            (directory / "two.json").write_text("{}", encoding="utf-8")
            records = {
                "one": {"thread": THREAD, "comment_id": 90, "submitted": True},
                "two": {"thread": THREAD, "comment_id": 91, "submitted": True},
            }
            with mock.patch.object(at_serve, "load",
                                   side_effect=lambda root, qid: records[qid]):
                self.assertTrue(questions.answered(root, THREAD, 91))
                self.assertFalse(questions.answered(root, THREAD, 92))


if __name__ == "__main__":
    unittest.main()
