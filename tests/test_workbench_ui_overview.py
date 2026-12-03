"""The global overview page (#177 W2): four sections, each failing on its own.

What these cases hold
---------------------
The ticket asks for four kinds of information on one screen, and the failures
worth pinning are the ones a screenshot cannot show:

* **a window is only as wide as the read** — a bounded tail that stopped early
  must say so, or 「近 7 天」 becomes a label over an afternoon (criterion 1);
* **a failure is not a zero** — an unreadable ledger, an unreadable event stream
  and an unreadable label cache each print 「—」 and a reason, never ``0``
  (criteria 1 and 2);
* **空项目／零在飞不报错** — a deployment with nothing in flight renders the
  empty state rather than an error (criterion 2);
* **one registry row is the whole registration** — the page reaches ``PAGES``,
  ``ROUTES`` and the nav without an edit in ``serve.py`` or ``page.py``
  (criterion 3).

What these cases deliberately do **not** hold: wording. The UI-单口径 ruling of
2026-12-02 makes this a UI ticket — 样式/模板/文案 changes need no new
assertions, and visual detail is collected in #189. So the assertions here are
about *mechanism*: which number is ``None``, whether a section is a refusal,
whether the route exists. Rewriting a sentence must never turn this file red.

Run: ``python -m pytest tests/test_workbench_ui_overview.py -q``
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from page_support import assert_page_invariants

from super_agent import (
    agent_config,
    workbench_root,
    workbench_ui_overview,
    workbench_ui_overview_activity,
    workbench_ui_overview_page,
    workbench_ui_registry,
    workbench_ui_serve,
    workbench_ui_view,
)

AGENT_DOC = {
    "schema_version": 1,
    "paths": {"state_dir": "data"},
    "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"},
    "engine": {"model_profile_file": ""},
}

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "alpha": {"repo": "owner/alpha", "cwd": ".", "mode": "assist",
                  "creation_mode": "pm_created", "issues": [1, 2],
                  "actions": ["collect"], "roles": ["worker", "qa"]},
        "beta": {"repo": "owner/beta", "cwd": ".", "mode": "observe",
                 "creation_mode": "pm_created", "issues": [],
                 "actions": ["collect"], "roles": ["worker"]},
    },
}

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def _main(page: str) -> str:
    """The rendered body only — the stylesheet's comments mention markup too."""
    return page.split("<main", 1)[-1].split("</main>", 1)[0]


def assignment(aid: str, *, repo="owner/alpha", issue=1, role="worker",
               status="working", key="", updated="2026-12-03T11:00:00+00:00",
               archived=""):
    return {
        "id": aid, "thread": f"{repo}#{issue}", "issue": issue, "role": role,
        "sid": "session_00000000-0000-0000-0000-000000000000",
        "session_key": key, "status": status, "input_comment_id": None,
        "delivery_comment_id": None, "delivery_cids": [], "delivery_marker": "",
        "matched_by": "", "created_at": updated, "updated_at": updated,
        "archived_at": archived, "tombstone": {},
    }


LEDGER = {
    "version": 1,
    "assignments": {
        "asg_1_worker_1": assignment("asg_1_worker_1", key="wk-alpha-1"),
        "asg_2_qa_1": assignment("asg_2_qa_1", issue=2, role="qa",
                                 status="waiting_review", key="qa-alpha-2",
                                 updated="2026-12-03T09:00:00+00:00"),
        "asg_3_worker_1": assignment("asg_3_worker_1", issue=3, status="blocked",
                                     key="", updated="2026-12-01T12:00:00+00:00"),
        # Archived rows must not count as in flight, whatever their status says
        # (ISS-195) — this is the reason the page calls ``closeout.open_now``
        # rather than testing ``status``.
        "asg_4_worker_1": assignment("asg_4_worker_1", issue=4,
                                     archived="2026-12-02T00:00:00+00:00"),
        "asg_5_worker_1": assignment("asg_5_worker_1", repo="owner/beta", issue=5,
                                     status="completed"),
    },
    "issues": {
        "owner/alpha#6": {"state": "idle"},
        "owner/beta#7": {"state": "idle"},
    },
    "pm_frames": {
        "qa_arbitration:asg_1_worker_1:900": {
            "at": "2026-12-03T06:00:00+00:00", "thread": "owner/alpha#1",
            "issue": 1, "exception": True, "comment_id": 900,
        },
        "pm:owner/alpha#1:901": {
            "at": "2026-12-03T07:00:00+00:00", "thread": "owner/alpha#1",
            "issue": 1, "exception": True, "comment_id": 901,
        },
    },
}


def event(kind: str, at: str, **extra) -> dict:
    row = {"type": kind, "at": at, "thread": "owner/alpha#1"}
    row.update(extra)
    return row


#: Events inside and outside the two windows, written oldest-last because that
#: is the order ``read_tail`` returns.
EVENTS = [
    event("thread.completed", "2026-12-03T11:30:00+00:00"),
    event("assignment.qa_review", "2026-12-03T11:00:00+00:00", verdict="reject"),
    event("session.rotated", "2026-12-03T10:00:00+00:00", key="qa-alpha-2"),
    event("assignment.qa_review", "2026-12-03T09:00:00+00:00", verdict="pass"),
    event("close_reconcile.blocked", "2026-12-03T08:00:00+00:00"),
    event("assignment.completed", "2026-12-01T12:00:00+00:00"),
    event("assignment.qa_review", "2026-11-28T12:00:00+00:00", verdict="reject"),
]


def labels_cache() -> dict:
    return {
        "1": [{"name": "stage:on-hold"}],
        "6": [{"name": "stage:on-hold"}],
        "99": [{"name": "stage:on-hold"}],
        "2": [{"name": "flow:standard"}],
    }


class _Workbench(unittest.TestCase):
    """A scratch workbench; nothing here touches the real deployment."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "wb"
        (self.root / "config").mkdir(parents=True)
        for name in ("data", "state", "handoff", "archive", "backups", "trash",
                     "auth"):
            (self.root / name).mkdir()
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.root / "allowlist.json").write_text(
            json.dumps(ALLOWLIST), encoding="utf-8")
        self.write_index(LEDGER)
        self.write_events(EVENTS)
        self.write_labels(labels_cache())
        self._saved = {key: __import__("os").environ.get(key) for key in (
            workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE)}
        for key in self._saved:
            __import__("os").environ.pop(key, None)
        agent_config._reset_cache()
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        import os

        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()

    # ------------------------------------------------------------------ helpers
    def write_index(self, payload) -> None:
        (self.root / "data" / "index.json").write_text(
            json.dumps(payload), encoding="utf-8")

    def write_events(self, rows: list[dict]) -> None:
        (self.root / "data" / "events.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def write_labels(self, payload: dict) -> None:
        directory = self.root / "data" / "github_cache"
        directory.mkdir(exist_ok=True)
        (directory / "labels.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        (directory / "meta.json").write_text(
            json.dumps({"fetched_at": NOW.timestamp(), "count": len(payload)}),
            encoding="utf-8")

    def inspection(self) -> dict:
        return workbench_ui_view.inspect(self.root)

    def overview(self) -> dict:
        return workbench_ui_overview.overview(self.inspection(), now=NOW)

    def page(self) -> str:
        return workbench_ui_overview_page.render_overview(self.overview())

    def window(self, key: str) -> dict:
        return next(item for item in self.overview()["activity"]["windows"]
                    if item["key"] == key)


class TestInFlight(_Workbench):
    """Section 1: every live assignment, cross-project, with hands and age."""

    def test_only_non_terminal_and_unarchived_rows_are_listed(self):
        view = self.overview()["inflight"]
        ids = [row["id"] for row in view["rows"]]
        self.assertEqual(sorted(ids), ["asg_1_worker_1", "asg_2_qa_1",
                                       "asg_3_worker_1"])
        self.assertEqual(view["total"], 3)

    def test_the_archived_row_is_not_in_flight_despite_its_status(self):
        """The ISS-195 case: archived wins over ``status``."""
        ids = [row["id"] for row in self.overview()["inflight"]["rows"]]
        self.assertNotIn("asg_4_worker_1", ids)

    def test_rows_are_oldest_activity_first(self):
        rows = self.overview()["inflight"]["rows"]
        self.assertEqual([row["id"] for row in rows],
                         ["asg_3_worker_1", "asg_2_qa_1", "asg_1_worker_1"])
        self.assertGreater(rows[0]["quiet_s"], rows[-1]["quiet_s"])

    def test_each_row_carries_the_five_facts_the_ticket_asks_for(self):
        row = next(item for item in self.overview()["inflight"]["rows"]
                   if item["id"] == "asg_1_worker_1")
        for field in ("issue", "repo", "state_label", "session_key", "quiet_s"):
            self.assertIn(field, row)
        self.assertEqual(row["repo"], "owner/alpha")
        self.assertEqual(row["session_key"], "wk-alpha-1")

    def test_a_missing_session_key_says_so_instead_of_rendering_blank(self):
        page = self.page()
        self.assertIn("未绑定会话", page)

    def test_an_unreadable_ledger_is_a_refusal_not_an_empty_list(self):
        (self.root / "data" / "index.json").write_text("{torn", encoding="utf-8")
        found = self.overview()["inflight"]
        self.assertFalse(found["ok"])
        self.assertIsNone(found["total"])
        page = self.page()
        self.assertIn('role="alert"', page)
        self.assertNotIn("<td>0</td>", page)


class TestActivity(_Workbench):
    """Section 2: the two windows, their families, and the reach of the read."""

    def test_the_24h_window_counts_each_family(self):
        counts = self.window("24h")["counts"]
        self.assertEqual(counts["closed"], 1)
        self.assertEqual(counts["rejected"], 1)
        self.assertEqual(counts["rotated"], 1)

    def test_a_qa_pass_is_not_a_return(self):
        """``assignment.qa_review`` appears with both verdicts; only reject counts."""
        self.assertEqual(self.window("24h")["counts"]["rejected"], 1)

    def test_the_7d_window_includes_what_24h_excludes(self):
        wide = self.window("7d")["counts"]
        self.assertEqual(wide["closed"], 2)
        self.assertEqual(wide["rejected"], 2)
        self.assertGreater(wide["closed"], self.window("24h")["counts"]["closed"])

    def test_arbitrations_come_from_frames_not_from_events(self):
        """The engine logs no arbitration event; a PM frame owns the fact.

        ``pm_frames`` here holds one ``qa_arbitration:`` key and one ordinary
        ``pm:`` verdict, both with ``exception=True`` — reading ``route.decided``
        or counting every exception frame would report two.
        """
        self.assertEqual(self.window("24h")["counts"]["arbitrations"], 1)

    def test_an_unreadable_pm_frames_table_leaves_the_count_unknown(self):
        payload = dict(LEDGER)
        payload.pop("pm_frames")
        self.write_index(payload)
        self.assertIsNone(self.window("24h")["counts"]["arbitrations"])
        self.assertIn("仲裁", self.page())

    def test_a_complete_read_says_it_read_everything(self):
        found = self.overview()["activity"]
        self.assertTrue(found["complete"])
        self.assertEqual(found["notes"], [])

    def test_a_truncated_read_reports_where_it_stopped(self):
        """Criterion 1: a window may only claim what the read covered."""
        rows = [event("thread.completed", f"2026-12-03T1{hour}:00:00+00:00")
                for hour in range(5)]
        self.write_events(rows)
        with self._patched(workbench_ui_overview_activity, "SCAN_ROWS", 3):
            found = self.overview()["activity"]
        self.assertFalse(found["complete"])
        self.assertTrue(found["notes"])

    def test_a_missing_event_stream_is_a_refusal(self):
        (self.root / "data" / "events.jsonl").unlink()
        found = self.overview()["activity"]
        self.assertFalse(found["ok"])
        self.assertIn("role=\"alert\"",
                      workbench_ui_overview_page.render_overview(self.overview()))

    def test_samples_cover_more_than_one_family(self):
        """A newest-N sample showed one family and hid the other three."""
        families = {row["family"] for row in self.window("24h")["samples"]}
        self.assertGreaterEqual(len(families), 3)

    def _patched(self, module, name: str, value):
        from unittest import mock

        return mock.patch.object(module, name, value)


class TestHealthCorner(_Workbench):
    """Section 3: the engine verdict, the delivery alert, the debt line."""

    def test_a_missing_health_snapshot_is_unknown_not_healthy(self):
        engine = self.overview()["health"]["engine"]
        self.assertIn(engine["level"], ("unknown", "bad"))

    def test_a_missing_delivery_state_is_reported_with_its_reason(self):
        alert = self.overview()["health"]["delivery"]
        self.assertFalse(alert["found"])
        self.assertTrue(alert["reasons"])

    def test_the_health_snapshot_is_read_when_present(self):
        (self.root / "data" / "health.json").write_text(json.dumps({
            "pid": 4242, "running": True, "phase": "running", "mode": "assist",
            "degraded": False, "code_commit": "abcdef1",
            "last_loop_at": "2026-12-03T11:59:00+00:00",
            "started_at": "2026-12-03T09:00:00+00:00",
            "active_assignments": 3,
        }), encoding="utf-8")
        engine = self.overview()["health"]["engine"]
        self.assertTrue(engine["found"])
        self.assertEqual(engine["active_assignments"], 3)

    def test_the_debt_line_refuses_to_invent_a_number(self):
        """``monitor.log`` records debts as prose; a count would be a guess."""
        debt = self.overview()["health"]["debt"]
        self.assertIsNone(debt["count"])
        self.assertTrue(debt["reason"])


class TestProjectCards(_Workbench):
    """Section 4: one row per project — in flight, held, last activity."""

    def test_every_configured_project_gets_a_row(self):
        names = [row["name"] for row in self.overview()["projects"]]
        self.assertEqual(names, ["alpha", "beta"])

    def test_in_flight_is_per_project(self):
        rows = {row["name"]: row["in_flight"]
                for row in self.overview()["projects"]}
        self.assertEqual(rows, {"alpha": 3, "beta": 0})

    def test_a_zero_held_count_is_a_zero_not_an_unknown(self):
        """Two answers differ: 「no held issue」 and 「could not be counted」."""
        held = self.overview()["held"]
        self.assertTrue(held["ok"])
        self.assertEqual(held["by_repo"].get("owner/beta"), 0)

    def test_a_held_issue_with_no_record_is_unattributed_not_guessed(self):
        held = self.overview()["held"]
        self.assertEqual(held["total"], 3)
        self.assertEqual(held["by_repo"].get("owner/alpha"), 2)
        self.assertEqual(held["unattributed"], 1)

    def test_an_unreadable_label_cache_makes_the_column_unknown(self):
        (self.root / "data" / "github_cache" / "labels.json").write_text(
            "{torn", encoding="utf-8")
        held = self.overview()["held"]
        self.assertFalse(held["ok"])
        page = self.page()
        self.assertIn('class="none"', page)

    def test_a_project_with_no_assignments_reports_no_activity(self):
        """A project the ledger has never mentioned has no activity to report."""
        self.write_index({"assignments": {"asg_1_worker_1": assignment(
            "asg_1_worker_1", key="wk-alpha-1")}, "pm_frames": {}})
        row = next(item for item in self.overview()["projects"]
                   if item["name"] == "beta")
        self.assertEqual(row["last_activity"], "")
        self.assertTrue(row["no_records"])


class TestEmptyDeployment(_Workbench):
    """Criterion 2: nothing in flight and no events is an empty state, not an error."""

    def test_an_empty_but_readable_deployment_renders(self):
        self.write_index({"assignments": {}, "pm_frames": {}})
        self.write_events([])
        view = self.overview()
        self.assertTrue(view["ok"])
        page = workbench_ui_overview_page.render_overview(view)
        # ``role="alert"`` also appears inside the stylesheet's own comments, so
        # the refusal is matched by its element and only inside ``<main>``.
        self.assertNotIn('<section class="error"', _main(page))
        self.assertIn("无记录", _main(page))

    def test_the_page_invariants_hold_on_an_empty_deployment(self):
        self.write_index({"assignments": {}, "pm_frames": {}})
        self.write_events([])
        assert_page_invariants(self, {"overview": self.page()},
                               require_meta=True, check_http=True)


class TestPageMarkup(_Workbench):
    """The rules every page of this service is held to."""

    def test_the_page_is_a_document_with_one_h1(self):
        assert_page_invariants(self, {"overview": self.page()},
                               require_meta=True, check_http=True)

    def test_it_carries_no_external_asset_and_no_script(self):
        """A local page must render with the network down (#81 M3)."""
        page = self.page()
        self.assertNotIn("<script", page)
        self.assertNotIn("https://", page)

    def test_every_number_that_could_not_be_computed_prints_the_unknown_mark(self):
        (self.root / "data" / "index.json").write_text("{torn", encoding="utf-8")
        self.assertIn(workbench_ui_overview_page.UNKNOWN, self.page())


class TestRegistration(_Workbench):
    """Criterion 3: the page is one registry row, and that row is enough."""

    def test_the_row_reaches_pages_routes_and_the_nav(self):
        self.assertIn("/overview", workbench_ui_serve.PAGES)
        self.assertIn("/overview", workbench_ui_serve.ROUTES)
        self.assertIn("/api/global.json", workbench_ui_serve.ROUTES)
        titles = {path: title for path, title, _name in workbench_ui_registry.nav()}
        self.assertIn("/overview", titles)

    def test_neither_serve_nor_page_names_the_route(self):
        """The mechanical form of 「只改注册表一处」."""
        for name in ("workbench_ui_serve.py", "workbench_ui_page.py"):
            text = (Path(__file__).resolve().parent.parent / "super_agent"
                    / name).read_text(encoding="utf-8")
            self.assertNotIn("/overview", text, name)

    def test_the_registry_row_is_the_one_that_answers(self):
        row = workbench_ui_registry.find("path", "/overview")
        self.assertIsNotNone(row)
        self.assertEqual(row.view, "workbench_ui_overview:overview")
        self.assertEqual(row.render, "workbench_ui_overview_page:render_overview")

    def test_the_renderer_runs_through_the_registry(self):
        insp = self.inspection()
        html = workbench_ui_registry.render_page("overview", insp)
        self.assertIn("<h1>", html)


if __name__ == "__main__":
    unittest.main()
