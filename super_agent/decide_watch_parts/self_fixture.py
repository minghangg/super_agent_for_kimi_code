"""The self-test playground: a copy of the real session files with fake sids.

Why this is a module (ISS-193 边改边打扫): the self-test must run against the
production state's *shape* without ever pointing at a live session. That rule -
copy the two files, then overwrite every id with a synthetic one - is one
subject, and it was sitting in the middle of a 3000-line consumer where the next
reader had to find it between the autostart shims and the self-test body.

Nothing here resolves configuration. The caller passes the two source paths and
the recipients it keeps, because the host module owns the ``DecideWatchConfig``
order and a second resolution here would let a fixture run read production.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

#: The synthetic prefix. Anything matching it is provably not a live session.
FAKE_SID = "session_5e55a000-0000-4000-8000-"

#: The self-test's stand-in PM identity.
FIXTURE_PM_KEY = "pm-neutral_project"


def build(root, *, sessions_source, bind_source, wanted) -> dict:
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
