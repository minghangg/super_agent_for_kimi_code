"""The ``dispatch_cli`` argument table (P4-7-C).

Input: nothing. Output: one :class:`argparse.ArgumentParser` with every flag the
dispatcher accepts. Failure: none of its own -- argparse reports bad arguments.
Ownership: the flags are a contract; the dispatcher's behaviour stays in
:mod:`super_agent.dispatch_cli`.

Why this module exists
----------------------
``dispatch_cli.main`` held a 150-line table inside a 389-line function, in a file
over the size target. The table decides nothing: it is the words a person types
and the help they read. The same split ``cli_parser`` makes for ``cli.py`` and
``issue_cli_parser`` makes for ``issue_cli.py``.

The table is built here, not imported back: no handler lives in this file, so
the direction stays one-way (``dispatch_cli`` imports this module).
"""
from __future__ import annotations

import argparse
import os

from . import agent_config as agentcfg


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Dispatch a task to a local kimi-code session and print its answer. "
            "Defaults to provider `codebuddy` with model `cb-deepseek-v4.1-flash` at "
            "that model's default_effort; override any of the three on the command line. "
            "The resolved choice is always printed."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python dispatch.py --task \"1+1=?\"            # house default: codebuddy + cb-deepseek-v4.1-flash\n"
            "  python dispatch.py --task \"1+1=?\" --provider DeepSeek-new \\\n"
            "      --model DeepSeek-new/deepseek-flash --effort high        # explicit override\n"
            "  python dispatch.py --task \"rebuild it\" --session session_15707049-…   # resume a session\n"
        ),
    )
    parser.add_argument("--task", required=False, default="", help="the task text to send")
    parser.add_argument(
        "--cwd", default="",
        help=("workspace dir for the session. ``session`` 取配置项 "
              "``agent.session_root``（长命会话创建目录，与工作台根不是一回事）；"
              "不给则用当前目录"))
    parser.add_argument(
        "--state-dir", default=agentcfg.state_dir(),
        help=("运行态根目录（事件流/台账）。缺省取 paths.state_dir（agent.json），"
              "再缺省看 SESS_EVENTS_STATE_DIR。自测必须给临时目录，否则写穿生产事件流"),
    )
    parser.add_argument(
        "--stop-marker", default="",
        help="absolute path of the cooperative STOP marker (default: <cwd>/.kimi/tools/STOP)",
    )
    parser.add_argument(
        "--no-stop-guard", action="store_true",
        help="do not append the cooperative STOP-marker guard to the task text",
    )
    parser.add_argument(
        "--session", default="",
        help=(
            "resume an existing session id instead of creating one; an archived "
            "session is restored first and the warm-up turn is skipped"
        ),
    )
    parser.add_argument("--persona", default="", help="system_prompt (persona) for the session")
    parser.add_argument("--name", default="", help="session name; omit to let a model name it")
    parser.add_argument(
        "--permission-mode", default="auto", choices=["manual", "yolo", "auto"],
        help=("permission mode (default: auto = Never Ask). 注意语义：yolo 是 Ask When Needed"
              "（风险动作仍会问），auto 才是完全自动"),
    )
    parser.add_argument(
        "--provider", default="",
        help=(
            "provider name from the kimi-code config (house default for a NEW "
            "session: codebuddy). e.g. codebuddy / DeepSeek-new / managed:kimi-code. "
            "An unknown name prints the choices and exits. "
            "With --session, omit it to keep the session's current provider."
        ),
    )
    parser.add_argument(
        "--model", default="",
        help=(
            "model alias from the kimi-code config (house default for a NEW "
            "session: cb-deepseek-v4.1-flash). An unknown alias, or one belonging "
            "to another provider, prints the choices and exits. "
            "With --session, omit it to keep the session's current model "
            "(user ruling 2026-10-31: dispatching must never overwrite the model "
            "somebody picked by hand)."
        ),
    )
    parser.add_argument(
        "--effort", default="",
        help=(
            "thinking effort (default: the chosen model's declared default_effort). "
            "Must be one of that model's support_efforts."
        ),
    )
    parser.add_argument(
        "--profile", default="",
        help=(
            "role whose model profile decides the model (qa / pm / steward / ...), "
            "read from the model profile table (#162). Mutually exclusive with "
            "--provider/--model/--effort: the model has exactly one source."
        ),
    )
    parser.add_argument(
        "--project", default="",
        help=(
            "project key whose model overrides apply (only with --profile). An "
            "undeclared key is refused -- a typo must not run on the global model."
        ),
    )
    parser.add_argument(
        "--rules-root", default="",
        help=(
            "the project's rules directory (P3-2): decides which <role>.md the "
            "new session reads. Independent of --cwd, which only decides where "
            "the process runs. Omitted means the pre-P3-2 derivation from --cwd."
        ),
    )
    parser.add_argument(
        "--credential-ref", default="",
        help=(
            "the project's credential pointer from its ProjectSpec (P3-3). "
            "Names the account this session's GitHub work uses; the value itself "
            "is never passed here and never logged."
        ),
    )
    parser.add_argument("--port", type=int, default=None, help="server port (default: auto-discover)")
    parser.add_argument("--timeout", type=float, default=600, help="seconds to wait (default 600)")
    parser.add_argument(
        "--no-activate", action="store_true",
        help="skip the warm-up turn that activates a fresh session",
    )
    parser.add_argument(
        "--create-session", "--activate-only",
        dest="activate_only", action="store_true",
        help="只建会话并跑 warm-up，不发任务（= 旧名 --activate-only；"
             "建完用 --session <id> 发第二条命令）",
    )
    parser.add_argument("--json", action="store_true", help="also print a JSON result block")
    parser.add_argument(
        "--ctx-force", action="store_true",
        help="越过 ctx 门禁（≥90%% 仍拒；issue #12 救场用，会在 ledger 留 forced=true）",
    )
    parser.add_argument(
        "--allow-retired", action="store_true",
        help="越过退役 sid 清单（ISS-29；默认拒绝给已退役 sid 派单）",
    )
    parser.add_argument("--role", default=os.environ.get("AGENT_ROLE", "pm"),
                        help="记录 ctx-gate 用的角色（默认取 AGENT_ROLE/pm）")
    parser.add_argument(
        "--detach", action="store_true",
        help="submit the prompt and return the session id immediately (do not wait for the answer)",
    )
    parser.add_argument(
        "--fetch", action="store_true",
        help="only print the session's latest assistant message (no new prompt)",
    )
    parser.add_argument(
        "--round-no", type=int, default=1,
        help="本单第几轮派单（幂等键 prompt_id 的一段，默认 1）",
    )
    parser.add_argument(
        "--issue", default="",
        help="单号，仅用于拼幂等键 prompt_id（默认 adhoc）",
    )
    parser.add_argument(
        "--skip-quota-gate", action="store_true",
        help="ISS-40 诊断用：跳过派单前算力配额闸（正常派单不用）",
    )
    return parser


__all__ = ["build_parser"]
