"""The offline matrix proof for :mod:`super_agent.ctx_gate` (#173 拆分).

Why this is its own file
------------------------
``self_test()`` is 120 lines of assertions and no runtime behaviour. It sat in
``ctx_gate`` because that is where the matrix lives, and #173's threshold work
pushed the module past the size allowance (:mod:`tools.module_size`). Moving the
proof out is the split that rule asks for: the gate keeps the decision, this file
keeps the evidence.

How it reads the gate
---------------------
Every assertion calls ``gate.verdict`` / ``gate.usage_of``, and every threshold
name is read **through the module object**, not imported by value. Importing the
numbers would freeze a copy taken at import time, and the whole point of #173 is
that those names move when config says so. ``run(gate)`` therefore takes the
module and reads ``gate.THRESHOLD_*`` on each use.

The run starts from the shipped defaults: the checks quote 35/60/75/90 in their
own names, so proving them under a deployment's configured frame would assert a
line nobody set. Configuration taking effect is
``tests/test_ctx_gate_thresholds.py``'s job.
"""
from __future__ import annotations

import inspect
import json
import tempfile
import time
from pathlib import Path


def run(gate) -> int:
    """Run every check against ``gate``; return 0 when all pass."""
    gate.reload_thresholds({})
    verdict, usage_of, _is_fixed_key = gate.verdict, gate.usage_of, gate._is_fixed_key
    fails: list[str] = []
    total = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal total
        total += 1
        if not cond:
            fails.append(f"{name}{(' — ' + detail) if detail else ''}")

    check("长命 63% 拒派-60",
          verdict(0.63, "long-lived")[:2] == ("refuse-60", gate.EXIT_REFUSE_60),
          str(verdict(0.63, "long-lived")))
    check("长命 78% 拒派-75",
          verdict(0.78, "long-lived")[:2] == ("refuse-75", gate.EXIT_REFUSE_75))
    check("长命 59% 放行", verdict(0.59, "long-lived")[:2] == ("allow", gate.EXIT_OK))
    check("一次性 63% 拒派-35（用户 2026-11-10 规矩）",
          verdict(0.63, "one-shot")[:2] == ("refuse-35", gate.EXIT_REFUSE_35),
          str(verdict(0.63, "one-shot")))
    check("一次性 34% 放行", verdict(0.34, "one-shot")[:2] == ("allow", gate.EXIT_OK))
    check("一次性 35% 边界拒派-35",
          verdict(0.35, "one-shot")[:2] == ("refuse-35", gate.EXIT_REFUSE_35))
    check("一次性 35% --force 不绕过",
          verdict(0.35, "one-shot", True)[:2] == ("refuse-35", gate.EXIT_REFUSE_35))
    check("一次性 78% 拦截（按例外上报）",
          verdict(0.78, "one-shot")[:2] == ("refuse-75", gate.EXIT_REFUSE_75))
    check("ctx 未知放行",
          verdict(None, "long-lived")[:2] == ("allow-unknown", gate.EXIT_OK))
    check("--force 越过 63%", verdict(0.63, "long-lived", True)[1] == gate.EXIT_OK)
    check("--force 越过 78%", verdict(0.78, "long-lived", True)[1] == gate.EXIT_OK)
    check("--force 不能越过 90% 硬顶",
          verdict(0.90, "long-lived", True)[:2] == ("hard-cap", gate.EXIT_HARD_CAP),
          str(verdict(0.90, "long-lived", True)))
    check("--force 不能越过 95%（一次性同样）",
          verdict(0.95, "one-shot", True)[1] == gate.EXIT_HARD_CAP)
    check("0.751 落在 refuse-75（长命）",
          verdict(0.751, "long-lived")[:2] == ("refuse-75", gate.EXIT_REFUSE_75),
          str(verdict(0.751, "long-lived")))
    check("0.751 落在 refuse-75（一次性）",
          verdict(0.751, "one-shot")[:2] == ("refuse-75", gate.EXIT_REFUSE_75),
          str(verdict(0.751, "one-shot")))
    # PM 系差别化（用户 2026-11-14）：按 sessions.json 键名 pm-* 识别会话。
    with tempfile.TemporaryDirectory() as td:
        sp = Path(td) / "sessions.json"
        sp.write_text(json.dumps({"pm-demo": {"id": "s_pm"},
                                  "scout": {"id": "s_sc"}}), encoding="utf-8")
        check("PM 52% 拒派-60（用户令 50 线）",
              verdict(0.52, "long-lived", sid="s_pm", sessions_path=sp)[:2]
              == ("refuse-60", gate.EXIT_REFUSE_60),
              str(verdict(0.52, "long-lived", sid="s_pm", sessions_path=sp)))
        check("PM 42% 预警放行",
              verdict(0.42, "long-lived", sid="s_pm", sessions_path=sp)[:2]
              == ("warn", gate.EXIT_OK))
        check("PM 38% 普通放行",
              verdict(0.38, "long-lived", sid="s_pm", sessions_path=sp)[:2]
              == ("allow", gate.EXIT_OK))
        check("非 PM 会话 52% 仍放行（60 线不变）",
              verdict(0.52, "long-lived", sid="s_sc", sessions_path=sp)[:2]
              == ("allow", gate.EXIT_OK))
        check("一次性 worker 不套 PM 线",
              verdict(0.52, "one-shot", sid="s_pm", sessions_path=sp)[:2]
              == ("refuse-35", gate.EXIT_REFUSE_35))
    check("THRESHOLD_HANDOFF 恰为 0.75",
          gate.THRESHOLD_HANDOFF == 0.75, str(gate.THRESHOLD_HANDOFF))
    check("固定键白名单命中",
          _is_fixed_key("steward") and _is_fixed_key("pm-<项目>")
          and _is_fixed_key("qa-lwa-ISS-9")
          and _is_fixed_key(gate._joined("re", "ed") + "_1030"))
    check("一次性键不命中白名单", not _is_fixed_key("wk-paid-mail-20261101")
          and not _is_fixed_key("qa-ISS-19") and not _is_fixed_key("kimi"))
    # 自测要能被脚本当纯文本读：先占住去重键，免得「无 ctx_state」那条断言
    # 把一条设计内的 WARN 打到 stderr（WARN 本身行为不变，只是这里已记过）。
    gate._WARN_SEEN["self_test"] = time.time()
    check("usage 直取",
          usage_of({"ctx_state": "live", "context_usage": 0.63},
                   caller="self_test") == 0.63)
    check("usage 由 tokens/cap 算",
          abs((usage_of({"ctx_state": "live", "context_tokens": 630,
                         "max_context_tokens": 1000}, caller="self_test") or 0)
              - 0.63) < 1e-9)
    check("usage 取不到返回 None",
          usage_of({}, caller="self_test") is None
          and usage_of(None, caller="self_test") is None)
    check("空 status 不算 0%",
          usage_of({"ctx_state": "live", "status": {}}, caller="self_test") is None)
    # #94 顶部守卫：stale 与 absent 都不可判，无字段也算 absent。
    check("stale 不可判（诱饵数字不算）",
          usage_of({"ctx_state": "stale", "context_usage": 0.42,
                    "context_tokens": 297329, "max_context_tokens": 1000000},
                   caller="self_test") is None)
    check("stale 只留 tokens/cap 也不可判",
          usage_of({"ctx_state": "stale", "context_tokens": 297329,
                    "max_context_tokens": 1000000}, caller="self_test") is None)
    check("absent 不可判",
          usage_of({"ctx_state": "absent", "context_tokens": 5,
                    "max_context_tokens": 10}, caller="self_test") is None)
    check("无 ctx_state 按 absent",
          usage_of({"context_usage": 0.63}, caller="self_test") is None)
    check("live 正常判线",
          usage_of({"ctx_state": "live", "context_tokens": 297329,
                    "max_context_tokens": 1000000}, caller="self_test") == 0.297329)

    # The gate must call the injected provider, not read a state endpoint itself.
    gate_src = inspect.getsource(gate.gate)
    check("门禁复用注入的 status_provider（不自己读 /state）",
          "cfg.status_provider(sid)" in gate_src)
    check("门禁不直接打 /state 接口", "/state/" not in gate_src)

    check("阈值 60/90 未被改大",
          gate.THRESHOLD_REFUSE == 0.60 and gate.THRESHOLD_FORCE_HARD == 0.90,
          f"{gate.THRESHOLD_REFUSE}/{gate.THRESHOLD_FORCE_HARD}")

    print(f"--self-test: {total - len(fails)}/{total} 通过")
    for line in fails:
        print(f"  FAIL  {line}")
    return 0 if not fails else 1
