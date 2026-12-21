"""The ``issue_cli`` argument table (#196 P0-2).

Why this module exists
----------------------
``issue_cli.py`` is over the size line and §3.1.1 asks every change to shrink it.
The largest block that decides nothing is the parser: twelve subcommands and the
help text a person reads before running any of them. Splitting it out means the
shell holds the *steps* and this file holds the *words people type* - the same
split ``cli_parser`` already makes for ``cli.py``.

The command functions are **passed in**, not imported: they live in
``issue_cli``, which imports this module, and an import back would be a cycle.
"""
from __future__ import annotations

import argparse

from . import markers


def build_parser(commands: dict) -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="issue_cli",
        description="GitHub issue channel: policy, prefixes, ledger, HTTP.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(parser):
        parser.add_argument("--role", help="角色名（默认取 AGENT_ROLE）")
        parser.add_argument("--project", help="项目短名（见项目表）")
        parser.add_argument("--dry-run", action="store_true", help="只打印请求，不发")
        parser.add_argument("--projects-file", help="项目表路径")
        parser.add_argument("--roles-file", help="角色覆盖表路径（未跟踪）")
        parser.add_argument("--env-file", help="含 GITHUB_TOKEN 的文件")
        parser.add_argument("--allowlist", help="项目策略表路径（create 入册用）")
        parser.add_argument("--config", help="引擎配置路径（读归档命令）")

    p = sub.add_parser("verify", help="核 token：身份与各仓可见性")
    common(p)
    p.set_defaults(func=commands["cmd_verify"])

    p = sub.add_parser("create", help="建单（supervisor）；默认挂起 stage:on-hold")
    common(p)
    p.add_argument("--title", required=True)
    p.add_argument("--body", default="")
    p.add_argument("--body-file")
    p.add_argument("--labels", default="")
    p.add_argument("--flow", default="standard", choices=["standard", "at"],
                   help="分支标签 flow:<值>，默认 standard；建单即打，避免漏选分支")
    p.add_argument("--worker-name")
    p.add_argument("--open", action="store_true",
                   help="建单即开工（不挂 stage:on-hold）")
    p.set_defaults(func=commands["cmd_create"])

    p = sub.add_parser("open", help="开工：摘除 stage:on-hold（supervisor）")
    common(p)
    p.add_argument("--issue", type=int, required=True)
    p.set_defaults(func=commands["cmd_open"])

    p = sub.add_parser("hold", help="挂起：加回 stage:on-hold（supervisor）")
    common(p)
    p.add_argument("--issue", type=int, required=True)
    p.set_defaults(func=commands["cmd_hold"])

    p = sub.add_parser("comment", help="写评论（全部角色，自动加前缀）")
    common(p)
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--body", default="")
    p.add_argument("--body-file")
    p.add_argument("--worker-name")
    # ISS-99 five-part title. All four of --do/--notify/--project-key are
    # required together: a title missing one of them says less than the legacy
    # marker it replaces, and the engine would have to guess.
    p.add_argument("--do", default="",
                   help=f"动作（白名单 {len(markers.NOTIFY_ACTIONS)} 个）："
                        f"{'、'.join(markers.NOTIFY_ACTIONS)}")
    p.add_argument("--notify", default="",
                   help="通知谁：'No Notify' / 'All Active' / 会话键名 / 逗号分隔")
    p.add_argument("--project-key", dest="project_key", default="",
                   help="gh_projects.json 的项目键（如 lwa、superagent）")
    p.add_argument("--cid", default="",
                   help="本条回应的评论 id（可选；裁决/已归档通常没有）")
    p.add_argument("--session-key", dest="session_key", default="",
                   help="本会话键名，写成正文末行 <!-- session: … -->")
    p.set_defaults(func=commands["cmd_comment"])

    p = sub.add_parser("edit", help="改 issue 标题／正文（supervisor）")
    common(p)
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--title", default=None, help="新标题")
    p.add_argument("--body", default=None, help="新正文（与 --body-file 二选一）")
    p.add_argument("--body-file", default=None)
    p.add_argument("--note", default="", help="审计行里「改了什么」，缺省「正文更新」")
    p.set_defaults(func=commands["cmd_edit"])

    p = sub.add_parser("label", help="改阶段 label（supervisor/pm）；缺失 label 自动建")
    common(p)
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--add", default="")
    p.add_argument("--remove", default="")
    p.add_argument("--no-create", dest="no_create", action="store_true",
                   help="不自动创建缺失的 label（GitHub 挂载时仍会代建）")
    p.add_argument("--color", default="ededed", help="自动建 label 的颜色")
    p.set_defaults(func=commands["cmd_label"])

    p = sub.add_parser("flow", help="选择 Issue 的 AT/普通流程（supervisor）")
    common(p)
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--flow", required=True, choices=["at", "standard"])
    p.set_defaults(func=commands["cmd_flow"])

    p = sub.add_parser("close", help="关单（supervisor，且必须有 [QA] 评论）")
    common(p)
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--retro", action="store_true",
                   help="追溯关闭（无 QA 结论时用，必须配 --reason）")
    p.add_argument("--reason", default="", help="追溯理由（≥10 字）")
    p.add_argument("--strict", action="store_true",
                   help="归档失败时非零退出（缺省：打印警告并保留登记）")
    p.set_defaults(func=commands["cmd_close"])

    p = sub.add_parser("projects", help="列已登记项目；--discover 扫名下可开 issue 的仓")
    common(p)
    p.add_argument("--discover", action="store_true")
    p.set_defaults(func=commands["cmd_projects"])

    p = sub.add_parser("labels-init", help="建标准 label 集（幂等）")
    common(p)
    p.set_defaults(func=commands["cmd_labels_init"])

    p = sub.add_parser("bind", help="登记本单的 QA/worker/AT/PM 会话")
    common(p)
    # #166: the same fact under the name every other subcommand uses. ``--project``
    # alone meant each new PM hit "unrecognized arguments: --project-key" once
    # before finding the right spelling; the engine keys threads by the project
    # name either way, so the two spellings cannot disagree.
    p.add_argument("--project-key", dest="project_key", default="",
                   help="--project 的别名（与 comment 参数名一致）")
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--bind-role", required=True, choices=["qa", "worker", "at", "pm"])
    p.add_argument("--session", required=True)
    p.add_argument("--name", default="")
    p.add_argument("--allow-short-sid", action="store_true", dest="allow_short_sid",
                   help="逃生门：明知是残号也照登记（会打 WARN）")
    p.set_defaults(func=commands["cmd_bind"])

    from . import (
        issue_cli_query as _q,  # 懒导入：query 模块反向 import 本模块的 helpers
    )
    cmd_show, cmd_comments, cmd_list = _q.cmd_show, _q.cmd_comments, _q.cmd_list

    p = sub.add_parser("comments", help="列评论：时间 cid 首行（找 cid 用这条，别翻全文）")
    common(p)
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--grep", default="", help="只留正文含此串的评论")
    p.add_argument("--last", type=int, default=0, help="只留最后 K 条")
    p.add_argument("--full", action="store_true", help="打印正文（截 --chars）")
    p.add_argument("--chars", type=int, default=2000)
    p.add_argument("--first-page-only", action="store_true", dest="first_page_only",
                   help="只读第 1 页（最旧一批），明确标注结果不完整")
    p.set_defaults(func=cmd_comments)

    p = sub.add_parser("show", help="看单（默认不截断；截断时打印总字节）")
    common(p)
    p.add_argument("--issue", type=int, required=True)
    p.add_argument("--chars", type=int, default=_q.SHOW_CHARS_DEFAULT,
                   help=f"正文最多打印多少字符（默认 {_q.SHOW_CHARS_DEFAULT}）")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("list", help="列单")
    common(p)
    p.add_argument("--state", default="open")
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_list)
    return ap
