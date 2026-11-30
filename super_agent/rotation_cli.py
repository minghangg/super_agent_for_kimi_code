"""CLI and comment rendering for rotation records (#90).

Why this module exists
----------------------
``rotation.py`` crossed the 300-logic-line gate (305) with the CLI and the
markdown renderer inside it. Both are presentation concerns: they read nothing
the derivation functions do not already return, and nothing outside this file
calls them (the only entry was ``python -m super_agent.rotation``). Moving
them here keeps the derivation module under the gate and gives the CLI one
home; ``rotation.py`` keeps a thin ``__main__`` shim so the old invocation
still works.
"""
from __future__ import annotations

import json
import sys

from .rotation import (ORDERED_BY, TRIGGER_REASONS, RotationIncomplete,
                       collect, compose, self_check)


def render_markdown(rec: dict) -> str:
    """The comment body: a JSON block plus the four facts a person reads.

    The JSON block is the machine copy; the summary exists because a rotation
    record is read by someone answering "why did this happen", and they should
    not have to parse JSON to find out.
    """
    body = [
        f"### 换血记录 {rec.get('rotation_id') or ''}",
        "",
        f"- 角色：`{rec.get('role') or '?'}`",
        f"- 旧会话：`{rec.get('old_session') or '?'}`"
        f"（已归档：{'是' if rec.get('old_session_archived') else '否'}）",
        f"- 新会话：`{rec.get('new_session') or '?'}`"
        f"（由 {rec.get('new_session_created_by') or '未知方式'} 创建）",
        f"- 占用：{rec.get('old_ctx') or '?'} → {rec.get('new_ctx') or '?'}",
        f"- 原因：`{rec.get('trigger_reason')}`　下令者：`{rec.get('ordered_by')}`",
        f"- 下令时刻：{rec.get('ordered_at') or '?'}",
        f"- 交接档：`{rec.get('handoff_doc') or '?'}`",
    ]
    if rec.get("model_change"):
        change = rec["model_change"]
        body.append(f"- 模型变更：`{change.get('from')}` → `{change.get('to')}`")
    body += ["", "```json",
             json.dumps(rec, ensure_ascii=False, indent=2, sort_keys=True),
             "```"]
    return "\n".join(body)


def main(argv=None) -> int:
    """``python -m super_agent.rotation {show,record,check} --key <键>``.

    ``show``   print the derivable nine fields (no write)
    ``check``  the four self-checks; rc=1 when any fails
    ``record`` compose and print the comment body (posting is the caller's job:
               `issue_cli` owns comment policy and the five-part title)
    """
    import argparse

    ap = argparse.ArgumentParser(description="换血记录：9 项自动推导 ＋ 4 项人填")
    ap.add_argument("cmd", choices=("show", "record", "check"))
    ap.add_argument("--key", required=True, help="会话键名，如 scout 或 pm-<项目>-<尾>")
    ap.add_argument("--state-root", default="",
                    help="运行态根（events.jsonl / ledger.jsonl 所在）")
    ap.add_argument("--trigger-reason", default="", choices=("",) + TRIGGER_REASONS)
    ap.add_argument("--ordered-by", default="", choices=("",) + ORDERED_BY)
    ap.add_argument("--handoff-doc", default="")
    ap.add_argument("--model-from", default="")
    ap.add_argument("--model-to", default="")
    ap.add_argument("--feed-since", type=float, default=0.0,
                    help="零投喂判据的起点（epoch 秒）；0 = 跳过该项")
    args = ap.parse_args(argv)

    from . import sess_events

    root = args.state_root or str(sess_events.resolve_root())
    try:
        if args.cmd == "show":
            print(json.dumps(collect(args.key, state_root=root),
                             ensure_ascii=False, indent=2))
            return 0
        if args.cmd == "check":
            problems = self_check(args.key, state_root=root,
                                  journal_feed_after=args.feed_since)
            if problems:
                for p in problems:
                    print(f"✗ {p}")
                return 1
            print(f"✓ {args.key} 换血自检通过")
            return 0
        change = ({"from": args.model_from, "to": args.model_to}
                  if args.model_from or args.model_to else None)
        rec = compose(args.key, state_root=root,
                      trigger_reason=args.trigger_reason,
                      ordered_by=args.ordered_by,
                      handoff_doc=args.handoff_doc, model_change=change)
        print(render_markdown(rec))
        return 0
    except RotationIncomplete as exc:
        print(f"[rotation] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
