"""The ``password_set`` plan: one hash into ``config/workbench_ui.json`` (#176).

Why this module exists
----------------------
:mod:`super_agent.workbench_ui_auth` answers "what is configured"; this answers
"what would a password change do", in the shape every other write uses
(:func:`super_agent.workbench_config_plan.plan`). Keeping it a planner rather
than a bespoke write path is what buys the three #151 disciplines for free: a
preview that writes nothing, ``confirm: true`` before anything is touched, and a
snapshot-and-rollback transaction around the file.

It is registered under :data:`super_agent.workbench_config_service.GUARDED_OPERATIONS`
— route-visible, **not** listed on the configuration page. That split is
deliberate: the page's own test forbids the word "password" anywhere in its
markup (a credential field on a page that renders the whole config is how one
gets screenshotted), while the operation still needs the same gates and the same
transaction as every other write.

The plaintext never reaches the plan's document or evidence. ``password_hash`` is
computed here and the response says only that it changed — a preview that echoed
the input would be a preview that prints a password.
"""
from __future__ import annotations

import json

from .workbench_config_plan import IMMEDIATE, plan

#: The two body fields. ``confirm_password`` is checked here rather than in the
#: page so a script that posts the API gets the same typo protection a person does.
PASSWORD_KEY = "password"
CONFIRM_KEY = "confirm_password"


def password_set(root, doc: dict, body: dict) -> dict:
    """Set (or replace) the standing password hash.

    ``restart`` is ``immediate``: the page reads the file on every request, so a
    saved password is in force before the next one — unlike ``agent.json``, which
    the engine reads once at start.

    ``root`` may be ``None`` when the caller could not resolve a workbench root.
    That is a **named refusal**, never ``Path(None)``: the two states are "this
    deployment has no password" and "this process cannot find the deployment", and
    only the first may look like an empty document (#194 QA P0-2).
    """
    from . import workbench_ui_auth as auth_mod
    from . import workbench_ui_password as password_mod

    if root is None:
        reason = ("工作台根未解析，密码无处可写；先修 $SAFKC_WORKBENCH 或 "
                  "agent.json 的 engine.workbench_root")
        return _refusal(root, "root_missing", [reason])
    plain = body.get(PASSWORD_KEY)
    if not isinstance(plain, str) or not plain:
        return _refusal(root, "password_required",
                        ["password_set 需要 password（明文只在这次请求里用一次）"])
    problem = password_mod.policy_problem(plain)
    if problem:
        return _refusal(root, "password_too_weak", [problem])
    repeated = body.get(CONFIRM_KEY)
    if repeated is not None and str(repeated) != plain:
        return _refusal(root, "password_mismatch", ["两次输入的密码不一致"])
    current, read_problem = auth_mod.document(root)
    if read_problem:
        return _refusal(root, "config_unreadable", [read_problem])
    # A copy, not the caller's object: ``service.plan`` renders a diff from the
    # document it is handed, and mutating the argument would make the "before"
    # side of that diff wrong.
    candidate = json.loads(json.dumps(current))
    section = candidate.get(auth_mod.SECTION)
    if not isinstance(section, dict):
        section = {}
    replaced = bool(str(section.get("password_hash") or "").strip())
    section["password_hash"] = password_mod.hash_password(plain)
    candidate[auth_mod.SECTION] = section
    candidate.setdefault("schema_version", 1)
    warnings = ["只存哈希，明文不落盘、不进日志与事件流",
                "改密码后所有已签发的会话立即失效（Cookie 由哈希派生）"]
    if replaced:
        # QA 7357078547 P2: the previous wording promised 「本页会重新签发一个
        # 会话」 and the apply answer carries no ``Set-Cookie`` at all, so the
        # browser that asked for the change is signed out by it. The sentence now
        # says what happens: this session ends, sign in again with the new one.
        warnings.append("旧密码立刻作废：**当前会话也会失效**，改完要用新密码重新登录")
    return plan(target=auth_mod.FILE_REL, document=candidate, restart=IMMEDIATE,
                warnings=warnings, extra={"replaced": replaced,
                                          "target": auth_mod.FILE_REL,
                                          "requires_relogin": True})


def _refusal(root, code: str, errors: list[str]) -> dict:
    """A refusal that still names its target and class (判据 9)."""
    from . import workbench_ui_auth as auth_mod

    return plan(target=auth_mod.FILE_REL, document={}, restart=IMMEDIATE,
                code=code, errors=errors)


#: Re-exported so a caller reading the file name does not need two imports.
FILE_REL = "config/workbench_ui.json"

__all__ = ["CONFIRM_KEY", "FILE_REL", "PASSWORD_KEY", "password_set"]
