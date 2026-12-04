"""The self-test's ledger rows, its playground, and its expectation of how many
go out at once.

Why this is a module (ISS-193 边改边打扫): these functions are pure - they build
a row dict, copy a fixture, or count rows in a file, and touch no host state. The
two that must know the host's configure surface take those facts as parameters
instead of reaching back for them.

:func:`build_fixture` used to be its own module. It is one function with one
caller, so it met none of the three ``§3.2`` thresholds and read as debris
(QA cid 7396398292 P1-B). It belongs beside the rows the self-test writes: both
exist only to give the self-test a playground, and neither resolves config.

The counting rule is worth its own attention because it has to agree with the
scanner under test, and disagreement is silent: the self-test would pass while
proving nothing.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from datetime import datetime
from pathlib import Path

#: Files :func:`reset_playground` clears so a run starts from nothing.
RUN_FILES = ("delivery_watch_state.json", "delivery_watch.log",
             "delivery_undelivered.log", "delivery_watch_stats.jsonl")

#: The playground repo every synthetic row names.
FIXTURE_REPO = "owner/neutral_project"

#: The synthetic sid prefix. Anything matching it is provably not a live session.
FAKE_SID = "session_5e55a000-0000-4000-8000-"

#: The self-test's stand-in PM identity.
FIXTURE_PM_KEY = "pm-neutral_project"


def build_fixture(root, *, sessions_source, bind_source, wanted) -> dict:
    """Copy the two session files into ``root`` and fake every id it keeps.

    Returns the rewritten sessions table. ``sessions_source`` / ``bind_source``
    are required: a caller that cannot name them gets a refusal, never a
    production read (the fixture's whole point is that it cannot touch one).
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    for name, source in (("sessions.json", sessions_source),
                         ("issue_sessions.json", bind_source)):
        if source is None:
            raise RuntimeError(f"未注入自检夹具 {name}，拒绝读生产状态")
        shutil.copyfile(source, root / name)
    db = json.loads((root / "sessions.json").read_text(encoding="utf-8"))
    fake = {}
    for i, (key, value) in enumerate(sorted(db.items()), start=1):
        if key not in wanted:
            continue
        rec = dict(value) if isinstance(value, dict) else {"id": value}
        rec["id"] = FAKE_SID + f"{i:012d}"
        fake[key] = rec
    fake.setdefault(FIXTURE_PM_KEY, {"id": FAKE_SID + "000000000999"})
    (root / "sessions.json").write_text(
        json.dumps(fake, ensure_ascii=False, indent=1), encoding="utf-8")
    return fake


def cid_head_count(ledger, *, title_of, is_real_delivery) -> int:
    """How many rows go out at once: one per ``(repo, issue)`` with cid evidence.

    From the second row onward the same issue folds into a summary inside the
    window (``_window_open``), so a round's send count is "distinct issues with
    cid evidence", not "rows with a cid". A small ``(repo, issue)`` set is added
    for each row carrying a delivery title, so this stays in step with the
    scanner's own rule.

    ISS-99: a row only counts when its title claims a delivery. A legacy row
    with no title is skipped by the scanner for the same reason, so this must
    agree -- otherwise the self-test's expectation and the code under test
    disagree and the test proves nothing.

    ``title_of`` / ``is_real_delivery`` are passed in rather than imported: they
    belong to the host module, which imports this one.
    """
    seen: set = set()
    try:
        with Path(ledger).open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                if (str(row.get("role")).lower() != "worker"
                        or str(row.get("act")).lower() != "comment"
                        or row.get("ok") is not True
                        or not row.get("repo") or row.get("issue") is None
                        or not str(row.get("note") or "").startswith("cid:")):
                    continue
                title = title_of(str(row.get("note") or ""))
                if title is None or not is_real_delivery(title):
                    continue
                seen.add((row.get("repo"), row.get("issue")))
    except OSError:
        pass
    return len(seen)


def worker_row(issue=999, ok=True, **kw) -> dict:
    """A ledger row the self-test expects to be deliverable.

    Carries both ``cid:`` evidence and a ``title:`` first line: after E-2b a row
    without a cid is never delivered, and after ISS-99 one without a title is
    never counted. A case that wants to test "no evidence" overwrites ``note``.
    """
    row = {"t": datetime.now().isoformat(timespec="seconds"), "role": "worker",
           "act": "comment", "repo": FIXTURE_REPO,
           "issue": issue, "ok": ok,
           "note": f"cid:s{issue};title:[wk-selftest]-[完工]-[No Notify]-[lwa]"}
    row.update(kw)
    return row


def selftest_rec(issue, evidence, now, repo=FIXTURE_REPO) -> dict:
    """A complete delivery record, shaped the way ``scan_deliveries`` builds one."""
    project = repo.rsplit("/", 1)[-1].strip().lower() if "/" in str(repo) else ""
    return {"v": 1, "project": project, "repo": repo, "issue": issue,
            "worker_name": "wk-selftest", "worker_session": "",
            "pm_key": f"pm-{project}" if project else "", "pm_sid": "",
            "kind": "comment", "evidence": evidence, "ledger_line": 1,
            "detected_ts": now, "dl_id": f"dl-selftest-{evidence}"}


def append_row(ledger, row: dict) -> None:
    with Path(ledger).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def reset_playground(root, *, ledger_lines=None, copy_from=None, baseline=True,
                     configure, default_state, save_state) -> dict:
    """Clear the run files and point the host at ``root``; returns a path map.

    ``baseline=True`` (the default) first writes a state saying the baseline is
    established, with ``offset`` at the current end of the ledger. Without it
    every first round takes the "five-way rebuild, seek EOF, consume nothing"
    path, and the A-O cases all go quiet while still reporting pass -- the S1
    hole in another shape.

    ``configure`` / ``default_state`` / ``save_state`` are the host's own
    functions: passing them keeps the configure surface in one place.
    """
    root = Path(root)
    for name in RUN_FILES:
        try:
            (root / name).unlink()
        except OSError:
            pass
    target = root / "ledger.jsonl"
    if copy_from is not None:
        shutil.copyfile(copy_from, target)
    else:
        with target.open("w", encoding="utf-8") as fh:
            for row in (ledger_lines or []):
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    configure(delivery_state_path=root / "delivery_watch_state.json",
              delivery_stats_path=root / "delivery_watch_stats.jsonl",
              delivery_log_path=root / "delivery_watch.log",
              undelivered_path=root / "delivery_undelivered.log",
              sessions_path=root / "sessions.json",
              bind_path=root / "issue_sessions.json",
              ledger_path=target,
              health_state_path=root / "supervisor_health_state.json",
              cursor_path=root / "decide_watch_cursor.json",
              log_path=root / "decision_watch.log",
              lock_path=root / "decide_watch.lock")
    os.environ["DELIVERY_NO_INJECT"] = "1"
    if baseline:
        st = default_state()
        st["baseline_established"] = True
        # An empty ledger (size == 0) is a normal state: after U2 an offset of 0
        # no longer triggers a rebuild, so no seed row is needed here. Case P
        # tests exactly this path.
        st["offset"] = target.stat().st_size
        st["last_heartbeat"] = time.time()      # keep the heartbeat out of H's count
        st["last_pending_check"] = time.time()
        save_state(st)
    return {"root": str(root), "ledger": str(target)}
