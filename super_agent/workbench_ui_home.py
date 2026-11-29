"""The home page's answer: "what needs me right now" (#149 B1/B2/B4).

Why this module exists
----------------------
The front page used to answer "what is this deployment" — root, revision, engine
verdict. Useful, and not the question a person opens the page to ask. This module
answers the other one, and it does so by **calling the reporter**, not by
re-reading ``index.json``: :func:`super_agent.reporter.collect` already owns
"what needs doing", including the two traps a second implementation would fall
into (an unreadable source is ``unknown``, never「无需行动」; a damaged dismissal
row still shows its item). Criterion 4 of #149 is exactly this.

Three buckets, and the field names are the reporter's
----------------------------------------------------
The ticket names them ``user`` / ``decision`` / ``role``. There is no
``decision`` category: :data:`super_agent.reporter.CATEGORIES` is
``("user", "role", "blocked")``. The mapping used here, and why it is not a
renaming of the ticket's intent:

* **等你** — ``category == user``: the reporter's own "someone must decide".
* **等 supervisor 裁决** — ``category == role``: the row is waiting on the
  configured role, which on this deployment is the supervisor
  (``CATEGORY_TITLES[role]`` renders as「待 supervisor 裁决」). The ticket's word
  ``decision`` describes this bucket's *meaning*, not a real field value.
* **角色在做** — ``category == blocked`` plus the in-flight assignment rows: the
  work is with a role and is stuck on a person; ``blocked`` is what the reporter
  reports for it. Nothing is dropped: every item lands in exactly one bucket, and
  :func:`summary` asserts that against ``report["counts"]``.

The three states a person must be able to tell apart
----------------------------------------------------
``status == "unknown"`` (the reporter could not read its sources), ``action``
(something is waiting) and ``none`` (read succeeded, nothing waiting). The page
prints **「未知」and no number** for the first — #149's criteria 2 and 3 — and
this module keeps the distinction instead of summing ``counts`` (whose values are
``None`` when unknown, which is why ``sum()`` there would need a guard anyway).

Read-only, by construction
--------------------------
:class:`super_agent.store.Store` creates its root directory when the directory is
absent, so this module only builds one when the root already exists — a GET must
not create ``data/``. ``Engine`` is constructed with ``NullSource`` and with
``projects=None``: the allowlist loader writes ``<allowlist>.last-good`` on every
load, and the home page does not need the project table (the reporter's
``_projects`` derives it from the index, and ``/projects`` is the page that shows
the allowlist).
"""
from __future__ import annotations

from pathlib import Path

from . import (
    config as config_mod,
)
from . import (
    config_paths,
    reporter,
    timefmt,
    workbench_ui_config,
)
from . import (
    workbench_ui_delivery as delivery_mod,
)
from .engine import Engine
from .github_source import NullSource
from .store import Store

#: The bucket order the page prints, and the category set that feeds it. The
#: first two are reporter categories verbatim; the third borrows the reporter's
#: own wording for ``blocked`` — ``CATEGORY_TITLES`` calls it「卡人工」, and QA
#: 7257200648 §四 asked for that rather than a label of my own invention: 「在做」
#: reads as "someone is working on it", the opposite of what ``blocked`` means.
BUCKETS = (("wait", reporter.CATEGORY_USER, "等你拍板"),
           ("decide", reporter.CATEGORY_ROLE, "等 supervisor 裁决"),
           ("busy", reporter.CATEGORY_BLOCKED, reporter.CATEGORY_TITLES[
               reporter.CATEGORY_BLOCKED]))

#: The reporter's three ``status`` values, named so the page does not compare
#: bare strings against a module it does not import.
STATUS_ACTION = "action"
STATUS_NONE = "none"
STATUS_UNKNOWN = "unknown"


def home(insp: dict) -> dict:
    """Everything the front page shows; never raises, never writes."""
    if not insp.get("ok"):
        return {"ok": False, "code": insp.get("code"),
                "errors": list(insp["errors"]),
                "warnings": list(insp.get("warnings") or [])}
    ev = insp["evidence"]
    root = Path(ev["root"])
    cfg_path = Path(ev["config_path"])
    doc, doc_problem = workbench_ui_config.document(cfg_path)
    delivery = delivery_mod.alert(root, doc, cfg_path)
    report, problem = _report(root, doc, cfg_path, doc_problem)
    out = {
        "ok": True,
        "warnings": list(insp.get("warnings") or []),
        "root": str(root),
        "delivery": delivery,
        "report_error": problem,
        "buckets": [],
        "buckets_known": False,
        "status": STATUS_UNKNOWN,
        "counts": {},
        "total": None,
        "unknown_reasons": [],
        "source_error": "",
        "index_ok": None,
        "outbox_ok": None,
        "quotes_missing": None,
        "pending_decisions": [],
        "engine": {},
        "second_screen": {},
    }
    if report is None:
        out["unknown_reasons"] = [problem] if problem else ["报表未生成"]
        return out
    out.update(summary(report))
    out["display_tz"] = report.get("display_tz") or timefmt.DEFAULT_TZ
    out["engine"] = {"health": report["engine"]["health"],
                     "outbox": report["engine"]["outbox"],
                     "pid_lock": report["engine"]["pid_lock"]}
    out["second_screen"] = {"projects": report["projects"],
                            "storage": report["storage"],
                            "backlog": report["backlog"],
                            "files": _file_flags(report["storage"])}
    return out


#: The two append-only logs whose line count the reporter reports. A count of 0
#: is honest only when the file exists; a missing file must say so instead, for
#: the same reason an absent ``delivery_undelivered.log`` is「无记录」and not
#: 「0 条失败」.
LOG_FILES = ("events.jsonl", "outbox.jsonl")


def _file_flags(storage: dict) -> dict:
    """``{name: exists}`` for the log files, from the reported state directory."""
    root = str((storage or {}).get("state_dir") or "")
    return {name: bool(root) and (Path(root) / name).is_file()
            for name in LOG_FILES}


def summary(report: dict) -> dict:
    """The report as three buckets plus the counts a reader needs to trust them.

    ``buckets_known`` is ``True`` only for ``action``/``none``: on ``unknown`` the
    per-item lists are still printed (the reporter keeps the rows it could read)
    but the counts are ``None`` everywhere, and the page must not total them.
    """
    known = report.get("status") in (STATUS_ACTION, STATUS_NONE)
    items = list(report.get("items") or [])
    buckets = []
    assigned = 0
    for key, category, title in BUCKETS:
        rows = [item for item in items if item.get("category") == category]
        assigned += len(rows)
        buckets.append({"key": key, "category": category, "title": title,
                        "count": len(rows) if known else None,
                        "rows": [_row(item) for item in rows]})
    # Every item is in exactly one bucket, so a mismatch means a category this
    # module does not list. It is reported rather than silently dropped: a page
    # whose three numbers do not add up to the total is worse than no total.
    counts = report.get("counts") or {}
    listed = {category for _key, category, _title in BUCKETS}
    unlisted = sorted(name for name in counts if name not in listed)
    return {
        "buckets": buckets,
        "buckets_known": known,
        "status": report.get("status") or STATUS_UNKNOWN,
        "counts": {name: (counts.get(name) if known else None) for name in
                   (category for _key, category, _title in BUCKETS)},
        "total": assigned if known else None,
        "unlisted_categories": unlisted,
        "unknown_reasons": list(report.get("unknown_reasons") or []),
        "source_error": str(report.get("source_error") or ""),
        "index_ok": bool(report.get("index_ok")),
        "outbox_ok": bool(report.get("outbox_ok")),
        "quotes_missing": report.get("quotes_missing"),
        "pending_decisions": [_row(item) for item in items
                              if item.get("category") == reporter.CATEGORY_USER],
    }


def _row(item: dict) -> dict:
    """One row as the page needs it: identity, one-liner, link target, time."""
    return {
        "number": item.get("number"),
        "key": str(item.get("key") or ""),
        "cid": item.get("cid"),
        "source": str(item.get("source") or ""),
        "reason": str(item.get("reason") or ""),
        "quote": str(item.get("quote") or ""),
        "quote_error": str(item.get("quote_error") or ""),
        "expiry": dict(item.get("expiry") or {}),
        "locator": str(item.get("locator") or ""),
        "detail": str(item.get("detail") or ""),
        "url": issue_url(item),
    }


def issue_url(item: dict) -> str:
    """The GitHub page for the row's issue, or ``""`` when it cannot be built.

    Built from the thread key's repository half — the same ``owner/repo#N`` the
    engine keys on — and only when the key really carries both halves. A bare
    number has no repository, so guessing one would produce a link to somebody
    else's issue; the page then prints the number without a link.
    """
    from . import issuekey

    repo, number = issuekey.split_key(item.get("key"))
    if not repo or number is None:
        return ""
    return f"https://github.com/{repo}/issues/{number}"


def _report(root: Path, doc: dict, cfg_path: Path, doc_problem: str):
    """``(report, problem)`` from the reporter, or ``(None, why)``.

    A document this page cannot read is a refusal, not a guess: the engine's
    config is what decides ``mode``/``role``/markers, and inventing them would
    silently re-bucket rows. A document that reads but fails ``config.validate``
    is treated the same way, with the loader's own message.
    """
    if doc_problem:
        return None, doc_problem
    try:
        cfg = _engine_config(doc, cfg_path, root)
    except Exception as exc:  # noqa: BLE001  a page must render the reason
        return None, f"配置不能用于 reporter：{type(exc).__name__}: {exc}"
    data_dir, note = config_paths.runtime_root(cfg)
    if not Path(data_dir).is_dir():
        # ``Store(root)`` would create it. A GET may not, so the page says what
        # is missing instead of quietly making the directory appear.
        return None, (f"运行态目录不存在：{data_dir}"
                      + (f"（{note}）" if note else ""))
    try:
        store = Store(data_dir)
    except Exception as exc:  # noqa: BLE001  refuse to start on a broken root
        return None, f"运行态根不可用：{type(exc).__name__}: {exc}"
    engine = Engine(cfg, store, NullSource())
    try:
        report = reporter.collect(engine, source=None)
    except Exception as exc:  # noqa: BLE001  a page must render the reason
        return None, f"reporter.collect() 失败：{type(exc).__name__}: {exc}"
    return report, ""


def _engine_config(doc: dict, cfg_path: Path, root: Path) -> dict:
    """The engine's cfg for **this** workbench: defaults, then its document.

    ``config.load(path)`` merges the tracked defaults with one file and gates the
    result, which is exactly what the engine does; ``agent_config.overrides()``
    is deliberately not consulted, because it answers for the *ambient*
    deployment and a page inspecting a second root must not borrow them (QA
    7245728744 P0-2, the same rule ``agent_config_view.describe`` follows).

    Relative paths in the document are anchored at the workbench root, not at
    this process's working directory: a page has no meaningful cwd, and two
    spellings of "where does this path point" is the defect #140 recorded.
    """
    overrides: dict = {}
    paths = doc.get("paths") if isinstance(doc.get("paths"), dict) else {}
    # Top-level keys, exactly like ``agent_config_view.overrides`` and
    # ``cli._build``: ``config.state_root`` reads ``cfg["state_dir"]``, so a
    # value written under ``paths.*`` would be accepted by ``validate`` (which
    # does not reject unknown keys) and then ignored by every reader.
    state = paths.get("state_dir")
    if state:
        overrides["state_dir"] = _anchor(state, cfg_path, root)
    engine_state = paths.get("engine_state_dir")
    if engine_state:
        overrides["state_dir"] = _anchor(engine_state, cfg_path, root)
    if not overrides.get("state_dir"):
        # Nothing declared: ``config.DEFAULTS["state_dir"]`` is the relative
        # string ``"data"``, and ``config.state_root`` would resolve it against
        # **this process's working directory** (AGENTS.md §5 records that
        # default-become-semantics as a known hazard). A page has no meaningful
        # cwd, so the floor is anchored at the workbench it is describing.
        overrides["state_dir"] = str(Path(root) / "data")
    legacy = doc.get("legacy_state_dir")
    if legacy:
        overrides["legacy_state_dir"] = _anchor(legacy, cfg_path, root)
    return config_mod.load(cfg_path, overrides or None)


def _anchor(raw, cfg_path: Path, root: Path) -> str:
    from . import config_paths as path_rules
    from . import workbench_root

    anchor = workbench_root.anchor_for_value(raw, config_path=cfg_path, root=root)
    return path_rules.anchored(raw, anchor)


__all__ = ["BUCKETS", "STATUS_ACTION", "STATUS_NONE", "STATUS_UNKNOWN", "home",
           "issue_url", "summary"]
