"""The per-project grouping (#178 W3): work in hand, leftovers, recent closes.

What each case holds, and why it is here rather than in a render test
--------------------------------------------------------------------
* **A leftover is an issue, not an assignment.** The held ticket that triggers
  the whole feature has no assignment at all — the engine never triaged it — so
  a reader that walked ``assignments`` would report 「没有遗留单」 for exactly the
  tickets this page exists to surface.
* **Three triggers, each decidable on its own.** ``stage:on-hold`` comes from the
  label cache, 「quiet for more than N days」 from the ledger's witnesses, and the
  L3 debt from prose in ``monitor.log``. The cases below remove one source at a
  time; a page that silently merged them would answer 「0」 whenever one of the
  three could not be read.
* **Closed is the reconcile's word, not an assignment's status.** A re-opened
  thread keeps a ``completed`` row from its previous life.
* **The URL path is unchanged.** ``/projects/<name>`` is still the only detail
  route (#150's pattern), so adding the groups adds no path to the 404 list.

Run: ``python -m pytest tests/test_iss178_project_view.py -q -n 8``
"""
from __future__ import annotations

import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import iss178_support
from page_support import assert_m3_guards, assert_page_invariants

from super_agent import (
    agent_config,
    workbench_root,
    workbench_ui_projects,
    workbench_ui_serve,
    workbench_ui_view,
)
from super_agent import (
    workbench_ui_project_extra as extra,
)
from super_agent import (
    workbench_ui_projects_page as page_mod,
)

AGENT_DOC = {
    "schema_version": 1,
    "paths": {"state_dir": "data"},
    "github": {"token_env": "GITHUB_TOKEN", "token_file": "auth/github.env"},
    "engine": {"model_profiles_path": ""},
}

ALLOWLIST = {
    "schema_version": 1,
    "defaults": {"mode": "observe", "creation_mode": "pm_created"},
    "projects": {
        "alpha": {"repo": "owner/alpha", "cwd": ".", "mode": "assist",
                  "creation_mode": "pm_created", "issues": [1],
                  "actions": ["collect"], "roles": ["worker", "qa"]},
        "beta": {"repo": "owner/beta", "cwd": ".", "mode": "observe",
                 "creation_mode": "pm_created", "issues": [],
                 "actions": ["collect"], "roles": ["worker"]},
    },
}

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

#: The ledger fixtures live beside this file (:mod:`iss178_support`): the shapes
#: are the ledger's own, and a case that needs one field changed copies the base
#: document rather than restating the other forty keys.
LEDGER = iss178_support.base_ledger()
assignment = iss178_support.assignment
issue = iss178_support.issue


class _Workbench(unittest.TestCase):
    """A scratch workbench; nothing touches the real one."""

    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name) / "wb"
        (self.root / "config").mkdir(parents=True)
        for name in ("data", "state", "handoff", "archive", "backups", "trash",
                     "auth"):
            (self.root / name).mkdir()
        (self.root / "config" / "agent.json").write_text(
            json.dumps(AGENT_DOC), encoding="utf-8")
        (self.root / "allowlist.json").write_text(
            json.dumps(ALLOWLIST), encoding="utf-8")
        self.write_json("data/index.json", LEDGER)
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}]})
        self._saved = {key: os.environ.get(key) for key in (
            workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE)}
        for key in self._saved:
            os.environ.pop(key, None)
        agent_config._reset_cache()

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()
        self._tmp.cleanup()

    # ---------------------------------------------------------------- fixtures
    def write_json(self, rel: str, payload) -> None:
        (self.root / rel).write_text(json.dumps(payload), encoding="utf-8")

    def labels(self, mapping: dict, *, meta: dict | None = None,
               repo: str = "owner/alpha") -> None:
        """Write the label cache: ``mapping`` is every **open** issue's labels.

        ``repo`` is the repository the listing came from — what the engine now
        records, and the only thing that tells two repositories' 「#3」 apart
        (QA 7383222403 P0-2). A case that wants the pre-r2 shape passes ``""``.
        """
        cache = self.root / "data" / "github_cache"
        cache.mkdir(exist_ok=True)
        (cache / "labels.json").write_text(json.dumps(mapping), encoding="utf-8")
        (cache / "meta.json").write_text(
            json.dumps(meta or {"fetched_at": 1796300000, "repo": repo,
                                "count": len(mapping), "page": len(mapping),
                                "complete": True}),
            encoding="utf-8")

    def ui_config(self, payload) -> None:
        self.write_json("config/workbench_ui.json", payload)

    def inspection(self) -> dict:
        return workbench_ui_view.inspect(self.root)

    def view(self, name="alpha") -> dict:
        return extra.page_view(self.inspection(), name, now=NOW)

    def page(self, name="alpha") -> str:
        return page_mod.render_project(self.view(name), name)

    def threads(self, key: str) -> set[str]:
        return {row["thread"] for row in self.view()[key]}

    # ------------------------------------------------------------------ server
    def serve(self, *, token: str = "tok-178-abcdefghij"):
        server, chosen = workbench_ui_serve.make_server(
            token=token, inspect=self.inspection)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, chosen

    def get(self, server, path: str, *, token: str | None = None,
            host: str | None = None):
        url = f"http://127.0.0.1:{server.server_address[1]}{path}"
        if token:
            url += ("&" if "?" in url else "?") + f"t={token}"
        request = urllib.request.Request(url)
        if host is not None:
            request.add_header("Host", host)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")


class TestThreeGroups(_Workbench):
    """判据 1: the groups exist and each counts the right issues."""

    def test_work_in_hand_lists_live_assignments(self):
        view = self.view()
        self.assertEqual([row["thread"] for row in view["work"]],
                         ["owner/alpha#1"])
        self.assertEqual(view["work"][0]["session_key"], "wk-alpha-1")

    def test_a_quiet_issue_is_a_leftover(self):
        """13 days without a witness, no assignment: still a leftover."""
        self.assertIn("owner/alpha#2", self.threads("leftovers"))

    def test_a_held_issue_is_a_leftover_even_when_it_moved_yesterday(self):
        """The held ticket has no assignment and moved yesterday: label alone."""
        view = self.view()
        row = next(r for r in view["leftovers"] if r["thread"] == "owner/alpha#3")
        self.assertTrue(row["held"])
        self.assertLess(row["idle_days"], view["days"])

    def test_an_issue_that_is_live_quiet_and_closed_is_in_no_leftover_list(self):
        leftovers = self.threads("leftovers")
        for thread in ("owner/alpha#1", "owner/alpha#4"):
            self.assertNotIn(thread, leftovers)

    def test_another_projects_issues_never_appear(self):
        view = self.view()
        for key in ("work", "leftovers", "closed", "timeline"):
            for row in view[key]:
                self.assertTrue(row["thread"].startswith("owner/alpha#"), row)

    def test_recent_closes_come_from_the_reconcile(self):
        view = self.view()
        rows = view["closed"]
        self.assertEqual([row["thread"] for row in rows], ["owner/alpha#4"])
        self.assertEqual(rows[0]["cid"], 777, "cid 取关单前那条 PM 裁决")

    def test_a_close_older_than_the_window_is_not_recent(self):
        ledger = json.loads(json.dumps(LEDGER))
        ledger["close_reconcile"]["owner/alpha#4"]["checked_at"] = \
            "2026-11-01T00:00:00+00:00"
        self.write_json("data/index.json", ledger)
        self.assertEqual(self.view()["closed"], [])


class TestJudgement(_Workbench):
    """判据 2: the leftover rule is re-runnable and N is configurable."""

    def test_the_default_window_is_seven_days(self):
        self.assertEqual(self.view()["days"], 7)

    def test_n_comes_from_the_workbench_ui_document(self):
        self.ui_config({"schema_version": 1,
                        "workbench_ui": {extra.DAYS_KEY: 40}})
        view = self.view()
        self.assertEqual(view["days"], 40)
        self.assertNotIn("owner/alpha#2", self.threads("leftovers"),
                         "13 天没动，但上限已放到 40 天")

    def test_a_bad_n_falls_back_and_says_so(self):
        self.ui_config({"schema_version": 1,
                        "workbench_ui": {extra.DAYS_KEY: "seven"}})
        view = self.view()
        self.assertEqual(view["days"], extra.DEFAULT_LEFTOVER_DAYS)
        self.assertTrue(any("leftover_days" in note for note in view["notes"]), view)

    def test_an_out_of_range_n_is_refused_rather_than_clamped_silently(self):
        self.ui_config({"schema_version": 1, "workbench_ui": {extra.DAYS_KEY: 0}})
        view = self.view()
        self.assertEqual(view["days"], extra.DEFAULT_LEFTOVER_DAYS)
        self.assertTrue(view["notes"])

    def test_a_quiet_issue_carries_its_newest_event(self):
        row = next(r for r in self.view()["leftovers"]
                   if r["thread"] == "owner/alpha#2")
        self.assertEqual(row["last"]["kind"], "告警")
        self.assertIn("pm.verdict_unverified", row["last"]["text"])


class TestUnreadableSources(_Workbench):
    """判据 1/2: a source nobody can read answers 「—」, never 「没有」."""

    def test_a_missing_label_cache_makes_the_held_column_unknown(self):
        (self.root / "data" / "github_cache" / "labels.json").unlink()
        view = self.view()
        self.assertFalse(view["held"]["ok"])
        self.assertIsNone(view["held"]["count"], "读不到不等于 0")
        page = self.page()
        self.assertIn('role="alert"', page)
        self.assertIn("不等于 0", page)

    def test_the_quiet_rule_still_answers_when_the_cache_is_unreadable(self):
        (self.root / "data" / "github_cache" / "labels.json").unlink()
        self.assertIn("owner/alpha#2", self.threads("leftovers"))

    def test_a_missing_issues_table_is_reported_not_read_as_empty(self):
        ledger = {"assignments": {"asg_1": assignment("asg_1")}}
        self.write_json("data/index.json", ledger)
        view = self.view()
        self.assertTrue(any("issues" in note for note in view["notes"]), view)
        self.assertEqual(view["leftovers"], [])

    def test_a_torn_ledger_reports_and_shows_no_group(self):
        (self.root / "data" / "index.json").write_text("{nope", encoding="utf-8")
        view = self.view()
        self.assertTrue(view["notes"])
        self.assertEqual((view["work"], view["leftovers"], view["closed"]), ([], [], []))

    def test_an_unknown_project_is_refused_by_name(self):
        view = self.view("nope")
        self.assertFalse(view["ok"])
        self.assertEqual(view["code"], "project_unknown")


class TestClosureEvidence(_Workbench):
    """A closed issue is not a leftover — and the reader must know when it can tell.

    The live deployment measured the cost of getting this wrong: 15 of 19
    「遗留单」 were issues closed on GitHub with no ``close_reconcile`` record
    (they predate it). The label cache answers it, but only when its listing
    covered every open issue — one page of 100 is not a repository census.
    """

    def test_an_issue_absent_from_a_complete_listing_is_treated_as_closed(self):
        ledger = json.loads(json.dumps(LEDGER))
        ledger["issues"]["owner/alpha#6"] = issue(
            title="closed long ago", last="2026-09-01T00:00:00+00:00")
        self.write_json("data/index.json", ledger)
        self.assertNotIn("owner/alpha#6", self.threads("leftovers"),
                         "不在完整的未关列表里 ⇒ 已关，不是遗留")

    def test_an_incomplete_listing_is_not_read_as_closure(self):
        """A page of 100 says nothing about the 101st issue."""
        ledger = json.loads(json.dumps(LEDGER))
        ledger["issues"]["owner/alpha#6"] = issue(
            title="past the first page", last="2026-09-01T00:00:00+00:00")
        self.write_json("data/index.json", ledger)
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}]},
                    meta={"fetched_at": 1796300000, "count": 100,
                          "complete": False})
        self.assertIn("owner/alpha#6", self.threads("leftovers"),
                      "列表不完整时不许推断已关")

    def test_a_meta_without_the_flag_is_judged_by_its_count(self):
        """Files written before the flag existed: a short page is the last one."""
        # No ``page`` and no ``complete``: the count is the only evidence, and a
        # short page is the last one. ``repo`` is present because a snapshot that
        # cannot name its source is not attributable in a two-project deployment.
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}]},
                    meta={"fetched_at": 1796300000, "count": 3,
                          "repo": "owner/alpha"})
        self.assertIn(3, {row["issue"] for row in self.view()["leftovers"]})


    def test_an_issue_reopened_after_an_old_close_is_still_a_leftover(self):
        """``close_reconcile`` keeps history: an all-time set hides re-opened issues.

        The live deployment had the seven held tickets of #170/179-182/189/193
        in exactly this state — reconciled complete months ago, opened again,
        held today — and an all-time "ended" set reported zero leftovers.
        """
        ledger = json.loads(json.dumps(LEDGER))
        ledger["issues"]["owner/alpha#7"] = issue(title="held again")
        ledger["close_reconcile"]["owner/alpha#7"] = {
            "status": "completed", "checked_at": "2026-07-01T00:00:00+00:00",
            "first_checked_at": "2026-06-30T00:00:00+00:00"}
        self.write_json("data/index.json", ledger)
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}],
                     "7": [{"name": extra.HOLD_LABEL}]})
        self.assertIn("owner/alpha#7", self.threads("leftovers"))

    def test_a_held_ticket_with_no_ledger_record_is_still_listed(self):
        """The cache's own repository is what places a ticket the ledger never saw.

        The engine skips ``stage:on-hold`` entirely, so the most typical leftover
        has no ``issues`` record at all. Attributing it therefore cannot depend on
        the ledger: the snapshot names the repository it was read from, and that
        repository owns its own numbers (QA 7383222403 P0-1).
        """
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}],
                     "8": [{"name": extra.HOLD_LABEL}]})
        view = self.view()
        self.assertIn("owner/alpha#8", self.threads("leftovers"))
        self.assertEqual(view["held"]["unattributed"], 0)
        row = next(r for r in view["leftovers"] if r["issue"] == 8)
        self.assertIsNone(row["idle_days"], "台账没记录时不许编时间")

class TestAttribution(_Workbench):
    """P0-1: one project's held tickets must not appear on another's page.

    ``github_cache/labels.json`` is keyed by **bare issue number** and names no
    repository, so a page that claims a held ticket has to answer 「这是哪个仓
    的」 through the ledger. Skipping that join gave every project the same
    eleven rows, and ``superagent`` listed the ``lwa`` repository's tickets —
    numbers that do not exist in its own repository at all (QA 7382519374).
    """

    def test_another_projects_held_ticket_is_not_listed_here(self):
        """``beta#5`` is held; ``alpha`` must not show it."""
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}],
                     "5": [{"name": extra.HOLD_LABEL}]})
        self.assertIn("owner/alpha#3", self.threads("leftovers"))
        self.assertNotIn("owner/beta#5", self.threads("leftovers"))

    def test_every_leftover_thread_belongs_to_this_project(self):
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}],
                     "5": [{"name": extra.HOLD_LABEL}]})
        for row in self.view()["leftovers"]:
            self.assertTrue(row["thread"].startswith("owner/alpha#"), row)

    def test_the_other_project_keeps_its_own_leftover(self):
        """The mirror of P0-1: a quiet issue of ``beta`` must still be found.

        Trusting a cache that names no repository dropped ``beta``'s quiet
        ticket from ``beta``'s own page — the same root cause, the opposite
        direction.
        """
        ledger = json.loads(json.dumps(LEDGER))
        ledger["issues"]["owner/beta#7"] = issue(
            title="beta quiet", last="2026-10-01T00:00:00+00:00")
        self.write_json("data/index.json", ledger)
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}],
                     "5": [], "7": []})
        view = extra.page_view(self.inspection(), "beta", now=NOW)
        self.assertEqual([row["thread"] for row in view["leftovers"]],
                         ["owner/beta#7"])

    def test_a_snapshot_without_a_repository_reports_what_it_could_not_place(self):
        """The pre-r2 snapshot shape: no source recorded, several projects listed.

        Nothing here may be guessed. The page names the numbers it could not
        place and why, so 「少了几张」 is visible instead of silent.
        """
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}],
                     "999": [{"name": extra.HOLD_LABEL}]}, repo="")
        view = self.view()
        # #3 is held **and** placed by the ledger; #999 is held with no record
        # anywhere. Without a source repository the second cannot be placed.
        self.assertEqual(view["held"]["unattributed"], 1)
        self.assertTrue(any("来源仓" in note for note in view["notes"]), view)
        page = self.page()
        self.assertIn("来源仓无法确定", page)

    def test_a_single_project_deployment_places_the_numbers_anyway(self):
        """One project means one possible writer, so the snapshot is conclusive.

        This is the live deployment's shape while ``meta.repo`` is still absent:
        the engine polls one repository, so numbers it cached cannot be another
        project's.
        """
        allowlist = json.loads(json.dumps(ALLOWLIST))
        allowlist["projects"] = {"alpha": allowlist["projects"]["alpha"]}
        self.write_json("allowlist.json", allowlist)
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}]},
                    repo="")
        view = self.view()
        self.assertEqual(view["held"]["unattributed"], 0)
        self.assertIn("owner/alpha#3", self.threads("leftovers"))


class TestTimelineOrder(_Workbench):
    """P1-1: an unknown time sorts last, not first."""

    def test_blank_times_are_not_at_the_top(self):
        # A held ticket the ledger knows but never stamped: its time is unknown.
        ledger = json.loads(json.dumps(LEDGER))
        ledger["issues"]["owner/alpha#8"] = {"state": "idle", "title": "",
                                            "last_event_ts": "",
                                            "needs_person": []}
        self.write_json("data/index.json", ledger)
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}],
                     "8": [{"name": extra.HOLD_LABEL}]})
        rows = self.view()["timeline"]
        self.assertGreaterEqual(sum(1 for r in rows if not r["at_local"]), 1)
        self.assertTrue(rows[0]["at_local"], f"首行不该是空时间：{rows[0]}")
        self.assertFalse(rows[-1]["at_local"], f"末行应是空时间：{rows[-1]}")

    def test_the_newest_event_comes_first(self):
        rows = self.view()["timeline"]
        stamps = [r["at"] for r in rows if r["at"]]
        self.assertEqual(stamps, sorted(stamps, reverse=True))


class TestPageSizeConstant(_Workbench):
    """P1-2: one page size, asked from the place that issues the request."""

    def test_the_cache_reader_asks_the_source(self):
        from super_agent.github import cache as cache_mod
        from super_agent.github import source as source_mod

        self.assertEqual(cache_mod.list_page_size(), source_mod.PER_PAGE)

    def test_the_listing_uses_the_named_page_size(self):
        """A page size that is not ``PER_PAGE`` would make ``complete`` wrong.

        Asserted on the request the source really issues and on the value the
        walk really receives, not on the module's source text: a rename or a
        reformat cannot make this pass, and a hard-coded 100 cannot make it
        fail for the wrong reason.
        """
        from super_agent.github import pagination as pagination_mod
        from super_agent.github import source as source_mod

        source = source_mod.LiveSource("owner/alpha", token="fake")
        seen = {}

        def fake_get(path, query=None):
            seen["query"] = dict(query or {})
            return []

        def fake_walk(page_of, *, page_size, max_pages=None):
            seen["page_size"] = page_size
            return pagination_mod.PagedRows(rows=[], complete=True)

        with mock.patch.object(source, "_get", fake_get), \
             mock.patch.object(source_mod, "walk_pages", fake_walk):
            rows, complete = source._get_listing()
            source._issue_page(1)      # the real page fetch, with the stub GET
        self.assertEqual((rows, complete), ([], True))
        self.assertEqual(seen["page_size"], source_mod.PER_PAGE,
                         "walk_pages 必须收到 self.page_size")
        self.assertEqual(seen["query"].get("per_page"), source_mod.PER_PAGE,
                         "请求必须带 per_page=PER_PAGE")
        self.assertEqual(source.page_size, source_mod.PER_PAGE)


class TestSourceRepository(_Workbench):
    """QA 7383222403 复验点 2／3：来源仓决定归属，台账不作否决项。

    Three cases, one per failure the reviewer reproduced:

    * a held ticket the ledger never saw still belongs to the repository the
      snapshot came from (r2 dropped it);
    * the same number in two repositories is claimed only by the snapshot's
      repository (r2 claimed it twice);
    * another repository's quiet ticket is not closed by this repository's
      listing (r2's ``open_numbers`` was a bare set).
    """

    def test_a_held_ticket_outside_the_ledger_belongs_to_the_snapshot_repository(self):
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}]},
                    repo="owner/alpha")
        self.assertIn("owner/alpha#3", self.threads("leftovers"))

    def test_the_same_number_in_two_repositories_is_claimed_once(self):
        """``beta#3`` is known only through the cache, which came from ``alpha``.

        The ledger records nothing about ``beta#3`` here, so the cache is the
        only possible source — and it belongs to ``alpha``. r2's bare set let
        both projects claim it (QA 7383222403 P0-2).
        """
        self.labels({"3": [{"name": extra.HOLD_LABEL}]}, repo="owner/alpha")
        self.assertIn("owner/alpha#3", self.threads("leftovers"))
        beta = extra.page_view(self.inspection(), "beta", now=NOW)
        self.assertNotIn("owner/beta#3",
                         {row["thread"] for row in beta["leftovers"]},
                         "缓存是 alpha 写的，beta 不许认领同一个号")

    def test_a_ledger_record_places_a_number_the_cache_belongs_elsewhere(self):
        """The opposite direction: the ledger still speaks for its own rows.

        ``beta#3`` has a ledger record, so the page lists it whatever the cache
        says — the cache is evidence about a repository, never a veto on the
        ledger's own threads.
        """
        ledger = json.loads(json.dumps(LEDGER))
        ledger["issues"]["owner/beta#3"] = issue(
            title="beta three", last="2026-10-01T00:00:00+00:00")
        self.write_json("data/index.json", ledger)
        self.labels({"3": [{"name": extra.HOLD_LABEL}]}, repo="owner/alpha")
        beta = extra.page_view(self.inspection(), "beta", now=NOW)
        self.assertIn("owner/beta#3",
                      {row["thread"] for row in beta["leftovers"]},
                      "台账有记录的单仍在列；缓存不是否决项")

    def test_another_repository_quiet_ticket_survives_this_listing(self):
        """``beta#7`` is quiet; the cache lists only alpha's open issues."""
        ledger = json.loads(json.dumps(LEDGER))
        ledger["issues"]["owner/beta#7"] = issue(
            title="beta quiet", last="2026-11-01T00:00:00+00:00")
        self.write_json("data/index.json", ledger)
        self.labels({"1": [], "2": [], "3": [{"name": extra.HOLD_LABEL}]},
                    repo="owner/alpha")
        beta = extra.page_view(self.inspection(), "beta", now=NOW)
        self.assertIn("owner/beta#7",
                      {row["thread"] for row in beta["leftovers"]},
                      "别的仓的列表不能把这张单判成已关")

    def test_the_snapshot_records_its_repository(self):
        """The writer half: ``meta.json`` carries who read the listing.

        Read through :func:`super_agent.workbench_ui_project_sources.source_repo`,
        the same reader the page uses, so the two halves cannot disagree about
        where the field lives.
        """
        from super_agent.github import cached
        from super_agent.workbench_ui_project_sources import source_repo

        class _Backend:
            repo = "owner/alpha"

            def issues_with_labels(self, _limit):
                return [1], {1: []}

            def listing_complete(self):
                return True

        target = self.root / "data" / "github_cache"
        cached.CachedLiveSource(_Backend(), root=target).issues(limit=10)
        self.assertEqual(source_repo(target), "owner/alpha")


class TestPage(_Workbench):
    """The markup: four sections, one h1, and only the documented URLs."""

    def pages(self) -> dict:
        return {"detail": self.page()}

    def test_the_detail_page_prints_the_four_sections(self):
        page = self.page()
        for heading in ("工作单（在飞）", "遗留单", "近期已关", "状态时间线"):
            self.assertIn(f"<h2>{heading}", page, heading)

    def test_every_table_has_a_caption(self):
        page = self.page()
        self.assertEqual(page.count("<table>"), page.count("<caption>"))

    def test_the_page_is_a_document_with_one_h1(self):
        assert_page_invariants(
            self, self.pages(),
            allow_urls=("https://github.com/owner/alpha/issues/4#issuecomment-777",))

    def test_the_judgement_is_printed_with_the_deployments_own_n(self):
        self.ui_config({"schema_version": 1, "workbench_ui": {extra.DAYS_KEY: 9}})
        self.assertIn("超过 9 天", self.page())

    def test_a_hostile_title_is_escaped(self):
        ledger = json.loads(json.dumps(LEDGER))
        ledger["issues"]["owner/alpha#3"]["title"] = "<script>alert(1)</script>"
        self.write_json("data/index.json", ledger)
        page = self.page()
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_the_detail_view_without_the_grouping_still_renders(self):
        """#148's own dict has no ``work`` key: the page must not blow up."""
        view = workbench_ui_projects.detail(self.inspection(), "alpha")
        self.assertNotIn("work", view)
        page = page_mod.render_project(view, "alpha")
        self.assertIn("在飞（非终态）", page)
        self.assertNotIn("遗留单", page)


class TestRoutes(_Workbench):
    """判据 3: no new page path; the JSON endpoint is one registry row."""

    def test_the_detail_route_still_answers_with_the_groups(self):
        server, token = self.serve()
        status, body = self.get(server, "/projects/alpha", token=token)
        self.assertEqual(status, 200)
        self.assertIn("遗留单", body)
        self.assertIn("wk-alpha-1", body)

    def test_the_json_endpoint_answers_the_same_groups(self):
        server, token = self.serve()
        status, body = self.get(server, "/api/project-groups.json?name=alpha",
                                token=token)
        self.assertEqual(status, 200)
        payload = json.loads(body)
        self.assertEqual([row["thread"] for row in payload["work"]],
                         ["owner/alpha#1"])
        self.assertEqual(payload["days"], 7)

    def test_the_json_endpoint_refuses_a_missing_name(self):
        body = extra.api_detail(self.inspection(), "")
        self.assertFalse(body["ok"])
        self.assertEqual(body["code"], "name_missing")

    def test_the_routes_sit_behind_the_existing_guards(self):
        server, token = self.serve()
        assert_m3_guards(
            self, server, ("/projects/alpha",),
            token=token, get=self.get, secret="owner/alpha",
            json_path="/api/project-groups.json?name=alpha")

    def test_a_get_writes_nothing(self):
        server, token = self.serve()
        before = {path.relative_to(self.root).as_posix():
                  (path.stat().st_mtime_ns, path.stat().st_size)
                  for path in sorted(self.root.rglob("*"))}
        for path in ("/projects/alpha", "/api/project-groups.json?name=alpha"):
            status, _body = self.get(server, path, token=token)
            self.assertEqual(status, 200, path)
        after = {path.relative_to(self.root).as_posix():
                 (path.stat().st_mtime_ns, path.stat().st_size)
                 for path in sorted(self.root.rglob("*"))}
        self.assertEqual(before, after)

    def test_the_route_list_grew_by_one_api_only(self):
        paths = set(workbench_ui_serve.ROUTES)
        self.assertIn("/api/project-groups.json", paths)
        self.assertIn("/projects/<项目短名>", paths)
        self.assertNotIn("/projects/groups", paths, "分组不是第二个页面")


if __name__ == "__main__":
    unittest.main()
