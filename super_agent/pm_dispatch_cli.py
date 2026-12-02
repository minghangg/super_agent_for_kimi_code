"""The argument surface of ``tools/pm_dispatch.py``, in one place.

Why a separate module (#166)
----------------------------
The shell had grown to just over the 300-logic-line target, and the largest single
block that decides nothing is the parser: five subcommands, eleven flags, and the
help text a PM reads before running any of them. Splitting it out means the shell
holds the *steps* and this file holds the *words people type* -- and a change to
help text stops being a change to step logic.

``BINDABLE`` and the step list are imported, not restated: a role this tool may
bind is decided by the tool, and a duplicate tuple here would let the parser
offer one the step refuses.
"""
from __future__ import annotations

import argparse

from . import pm_dispatch_state as state

#: Roles bindable by this tool. Kept beside the parser because that is what
#: offers them; the step re-checks the same tuple.
BINDABLE = ("worker", "qa", "at", "pm")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="pm_dispatch",
        description="PM 派单四步：start → check → bind → dispatch（每步可 back）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--project", help="allowlist 里的项目名")
        p.add_argument("--issue", type=int, help="单号")
        p.add_argument("--role", help=f"角色：{'/'.join(BINDABLE)}")
        p.add_argument("--allowlist", help="allowlist 路径（默认读 agent_config）")
        p.add_argument("--dry-run", action="store_true", help="只打印，不动外部世界")

    def github(p):
        """The two tables an AT dispatch reads (#185).

        Only ``start`` needs them: it is the step that reads the issue's labels
        and fetches the approved packet. They are forwarded to the requirements
        CLI rather than resolved here, so the PM's own ``--projects-file``
        decides which repository is meant -- a second resolution in the tool
        would be a second answer.
        """
        p.add_argument("--env-file", default="", help="含 GITHUB_TOKEN 的文件")
        p.add_argument("--projects-file", default="", help="GitHub 项目表路径")

    p = sub.add_parser("start", help="步骤 1：选项目/单号/角色，按 flow:* 分流")
    common(p)
    github(p)
    p.add_argument("--list", action="store_true", help="只列 allowlist 里的项目")
    p.add_argument("--assignment", default="",
                   help="AT 单必填：把调度包绑到哪个 assignment_id")
    p.add_argument("--auto", action="store_true",
                   help="接着跑完 check→bind→dispatch（各步闸门不变）")
    # The rest of the chain's flags live here too, because ``--auto`` calls the
    # same step functions and they read these names. They mean exactly what they
    # mean on ``bind``/``dispatch``; the help says so rather than a second set of
    # semantics existing on one command.
    p.add_argument("--session", default="", help="同 bind：已存在的 sid（配 --activated）")
    p.add_argument("--activated", action="store_true", help="同 bind：已看见 activated 行")
    p.add_argument("--create", action="store_true", help="同 bind：让本工具建会话")
    p.add_argument("--name", default="", help="同 bind：新会话键名")
    p.add_argument("--cwd", default="", help="同 bind：建会话的目录")
    p.add_argument("--timeout", type=int, default=300, help="同 bind/dispatch")
    p.add_argument("--body-file", help="同 dispatch：短令正文文件")
    p.add_argument("--from-router", action="store_true",
                   help="同 dispatch：用路由器写下的 task 正文")
    p.add_argument("--post-comment", action="store_true", help="同 dispatch：同时发评论")
    p.set_defaults(cmd="start")

    p = sub.add_parser("check", help="步骤 2：查绑定 + ctx 门禁，给四种结论")
    common(p)
    p.set_defaults(cmd="check")

    p = sub.add_parser("bind", help="步骤 3：建会话或接手已起的会话，登记绑定")
    common(p)
    p.add_argument("--session", default="", help="已存在的 sid（必须配 --activated）")
    p.add_argument("--activated", action="store_true",
                   help="确认你看到过 `[dispatch] activated (` 这一行")
    p.add_argument("--create", action="store_true", help="让本工具建会话并等 warm-up")
    p.add_argument("--name", default="", help="新会话键名（默认 角色-项目-单号）")
    p.add_argument("--cwd", default="", help="建会话的目录（默认按角色取真源）")
    p.add_argument("--timeout", type=int, default=300, help="等 activated 的上限秒数")
    p.set_defaults(cmd="bind")

    p = sub.add_parser("dispatch", help="步骤 4：发短令评论 + 投递帧")
    common(p)
    github(p)
    p.add_argument("--body-file", help="短令正文文件")
    p.add_argument("--from-router", action="store_true",
                   help="AT 单：用路由器写下的 task 正文（不手抄）")
    p.add_argument("--post-comment", action="store_true", help="同时发 Issue 评论")
    p.add_argument("--timeout", type=int, default=300)
    p.set_defaults(cmd="dispatch")

    p = sub.add_parser("back", help="回退：只归档不删除，帧收不回会明说")
    common(p)
    p.add_argument("--to", required=True, help=f"目标步骤：{'/'.join(state.STEPS)}")
    p.set_defaults(cmd="back")
    return ap
