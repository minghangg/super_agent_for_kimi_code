"""Public-function tests for Issue/session binding key compatibility."""
from __future__ import annotations

import unittest

from super_agent.engine_parts import issue_sessions as bindings


class Projects:
    def __init__(self, data):
        self.data = data


def keys(thread, project="demo"):
    return bindings.candidate_keys(
        thread, project_for_repo=lambda repo: project,
        project_for=lambda issue: project)


class CandidateKeys(unittest.TestCase):
    def test_qualified_key_wins_then_repo_short_and_project_names(self):
        self.assertEqual(keys("owner/repo#64"),
                         ["owner/repo#64", "repo#64", "demo#64"])

    def test_qualified_thread_never_falls_back_to_a_bare_issue_number(self):
        self.assertNotIn("64", keys("owner/repo#64"))

    def test_bare_number_keeps_its_legacy_key_then_project_alias(self):
        self.assertEqual(keys("64"), ["64", "demo#64"])

    def test_duplicate_project_and_repo_names_are_emitted_once(self):
        self.assertEqual(keys("owner/repo#64", project="repo"),
                         ["owner/repo#64", "repo#64"])

    def test_empty_and_non_issue_text_keep_the_original_contract(self):
        self.assertEqual(keys("  "), [])
        self.assertEqual(keys("not-an-issue"), ["not-an-issue"])


class ProjectForRepo(unittest.TestCase):
    def test_repository_match_is_normalized(self):
        projects = Projects({"projects": {
            "demo": {"repo": "Owner/Repo"}, "other": {"repo": "owner/other"}}})
        self.assertEqual(bindings.project_for_repo(projects, "owner/repo"), "demo")
        self.assertIsNone(bindings.project_for_repo(projects, "missing/repo"))

    def test_missing_project_data_is_no_match(self):
        self.assertIsNone(bindings.project_for_repo(None, "owner/repo"))
        self.assertIsNone(bindings.project_for_repo(Projects(None), "owner/repo"))


class IssueSessionEntry(unittest.TestCase):
    def test_first_matching_candidate_wins(self):
        expected = {"at": {"session": "session_qualified"}}
        ctx = bindings.IssueSessionContext(
            load_ledger=lambda: {"repo#64": {"at": {"session": "session_short"}},
                                 "owner/repo#64": expected},
            candidate_keys=lambda thread: ["owner/repo#64", "repo#64"])
        self.assertIs(bindings.issue_session_entry(ctx, "owner/repo#64"), expected)

    def test_no_matching_dictionary_is_an_empty_binding(self):
        ctx = bindings.IssueSessionContext(
            load_ledger=lambda: {"other": {"at": {}}, "bad": "text"},
            candidate_keys=lambda thread: ["missing", "bad"])
        self.assertEqual(bindings.issue_session_entry(ctx, "7"), {})


if __name__ == "__main__":
    unittest.main()
