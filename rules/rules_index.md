---
适用范围: 规则维护者（所有改动 rules/** 的角色）
版本: 2026-12-04
---

# 规则索引：条款 ↔ 能力／skill／工具／代码落点

> 立规：#197，用户 2026-12-03 令。政策条文在 `rules/charters/session_contract.md` §9
> 「规则文件正文不进测试断言」，本文件是它的**可执行清单**。
>
> **规则正文可以自由改写，测试不该因此变红。** 测试只许断言规则的**机制**
> （文件存在、可加载、层数正确、指针有效），不许断言措辞与条款文本。
> 条款「约束了什么能力、由哪个工具兜底」登记在这里。
>
> 为什么：咬文断言把措辞冻进了测试。改一句规则要同步改测试，改不动就不敢改规则，
> 规则于是停在原地说不清的地方。前科见 §6。

## 1. 维护钩子（本单新增，worker 交付必带）

**任何改动 `rules/**` 的交付，必须在同一笔里同步更新本文件。** 判据：

- 新增／删除／改名规则文件 ⇒ §3、§4 的登记表同步增删该行；
- 新增／改写一条**有落点**的条款（见 §5）⇒ §5 增删该行；
- 只是润色措辞、不改变约束对象 ⇒ 不必动本表，但交付里要写明「仅措辞」。

**QA 判据**：`git diff` 触及 `rules/**` 而未触及 `rules/rules_index.md`，
且交付未说明「仅措辞」⇒ `P1`。

## 2. 覆盖对账（可复跑）

本文件必须覆盖 `rules/charters/` 与 `rules/shared/` 下**全部** `.md`，零遗漏。
对账由 `tests/test_rules_index.py` 执行，也可手工：

```bash
python - <<'PY'
from pathlib import Path
root = Path("rules")
have = (root / "rules_index.md").read_text(encoding="utf-8")
files = sorted([p for p in (root / "charters").rglob("*.md")]
               + [p for p in (root / "shared").rglob("*.md")])
missing = [str(p.as_posix()) for p in files if p.as_posix() not in have]
print("missing:", missing or "none")
PY
```

`rules/candidates/` 是备选池，**不在覆盖范围**（未生效，且本单边界不动它）。

## 3. `rules/charters/` 逐文件登记

| 文件 | 角色／用途 | 关键条款 | 强制点（谁判、判什么） |
|---|---|---|---|
| `rules/charters/session_contract.md` | 全会话契约，所有角色适用（≤80 行，只写跨项目不变量） | §1 真源与身份（派令只写坐标、评论不等于送达）；§2 分支（AT marker 仅 AT）；§3 执行者红线；§4 工具与环境；§5 失败与停手；§6 结论与测试纪律；§7 会话创建 | `warmup` 注入；`markers.py` 解析首行；`tests/test_rule_budget.py` 行数闸 |
| `rules/charters/worker.md` | 一次性执行者（≤80 行） | §1 接单门禁；§2 T1/T2；§3 实现纪律（先想后写、交付必须本地 commit）；§4 测试与文件规模（超时×3、300 逻辑行、边改边打扫）；§5 交付评论顺序；§6 需求变化与异常 | `tools/module_size.py` 行数闸；`tools/delivery_check.py`；`full_suite_guard.py` 放行 `wk-*`、只拒 `pm-*` |
| `rules/charters/qa.md` | 独立验证（≤80 行） | §3 验证顺序与全量时机；§4 文件规模审计；§5 版本硬门禁；§6 结论格式与 fix packet；§7 红线 | `markers.py` 读 `fix_needed`；`tools/module_size.py`；`tests/test_rule_budget.py` |
| `rules/charters/pm.md` | 弱 PM · 确定性调度（≤80 行） | §1 唯一输入；§2 下一跳由路由器给出、第二次退回停手；§3 派单唯一入口；§3.1 短令只写坐标；§4 建会话；§5 状态；§6 禁止与汇报 | `super_agent.pm_router` 出 `target_role`；`pm_dispatch` 四步链；`markers.py` 读 `verdict` |
| `rules/charters/supervisor.md` | 建单、批准、裁决、关单 | §0 每单先选分支；§2 用户交互；§2.1 评论不等于送达；§2.2 重启引擎三判据；§3 批准；§5 最终关单与小单 L3 欠账 | `requirements approve` 绑 hash；`cli unblock` 恢复分支切换；`ctx_gate` 看 `busy=` |
| `rules/charters/analyst.md` | AT（需求分析师） | §2 每轮只做一个问题；§4 需求包硬性内容；§5 READY 与变更；§7 边界 | `requirements publish/validate`；`atserve` 问卷页；`issue_template_at.md` 字段模板 |
| `rules/charters/rotation.md` | 角色换血 | §0 三条铁律（随机尾／删旧键／记录进运维单）；§1 五步流水线；§5 supervisor 换血；§6.1 运维单七步 | `rotation show/record/check`；`sessions_ledger set/archive`；`console profile` 改模型 |
| `rules/charters/scout.md` | 只读侦察 | §2 红线；§3 产出格式；§4.5 固定报告单；§6 请求裁决书 | `gh_issue.py` 评论；`tools/pm_dispatch.py`；`keyname_scan.py` |
| `rules/charters/reviewer.md` | 独立复核 | §1 两种复核；§4 复核清单；§6 请求裁决书 | `gh_issue.py`；`delivery_check.py` 参照 |
| `rules/charters/auditor.md` | 规则层审计 | §1 四视角建议；§2 红线 | `gh_issue.py` 评论留档 |
| `rules/charters/planner.md` | 需求结构辅助 | §1 可做什么；§2 不能做什么 | `requirements validate` |
| `rules/charters/steward.md` | **已停用（仅留档）** | 全文不再加载；仍有效的保洁口径已并入 `supervisor.md` | 无落点；`CHARTER_MAP` 已移除该键，故 `steward-*` 键不加载本文件 |
| `rules/rules_layers.md` | 规则三层说明（全角色／规则维护者） | §1 三层各写什么；§2 角色读几层；§3 链式指针占位符；§4 文件头元数据；§5 本单搬家记录 | `charters.charter_layers`；两层模板；`tests/test_rules_index.py` 覆盖 |
| `rules/templates/workbench_layer.md` | 工作仓层模板（复制后生效） | 测试命令、体量判据、超限文件基准、拆分后必跑、全量归属、自检、cwd、跨项目来历表 | 判据 1 语言绑定的落点 |
| `rules/templates/project_layer.md` | 项目层模板（复制后生效） | 单项目命令、边界禁止项、专属来历、实测数字、协作事实 | 判据 2 单项目来历的落点 |

## 4. `rules/shared/` 逐文件登记

| 文件 | 类型 | 用途 | 关键条款 → 落点 |
|---|---|---|---|
| `rules/shared/rules/fail_loud.md` | rules | 失败必须响，全角色适用 | §2.1 失败必须响 → 具名异常或非零退出码＋`reason`；§2.2 网络抖动容忍 3 轮且 ≤10 分钟 → `--max-failures`；§2.3 禁止看似完好一直报错 → 连续 3 轮升级；§三 四类不算回退（勿误伤） |
| `rules/shared/rules/issue_template_at.md` | rules | AT 草稿正文与需求包字段模板 | §1 草稿正文；§2 需求包字段；§5 反例 → `requirements validate` |
| `rules/shared/rules/newtrack_common.md` | rules | safkc 通用纪律（全角色） | §1 真源与临时件；§2 命令时限（>15 秒后台）；§3 先建单再工作；§4 版本与交付（requirement marker **仅 AT**）；§5 上下文与换血 |
| `rules/shared/skills/delivery_check.md` | skills | worker 交付前自检 skill | 七条检查 → `tools/delivery_check.py`；页面模块只告警 → `is_page_module()` |
| `rules/shared/skills/engine_incremental_architecture.md` | skills | `engine.py` 增量维护指引 | §四 四类必须去新模块；§7.1 全量归属（wk 交付前必跑／QA 上手即起／PM 禁跑）；§十一 超线文件净降 → `tools/module_size.py` |
| `rules/rules_layers.md` | 说明 | 规则三层：全局／工作仓／项目各写什么、角色读几层、指针写法、搬家记录 | §1 判据 A／B → 两层模板；§2 角色表 → `charters.charter_layers`；§5 搬家记录 |
| `rules/templates/workbench_layer.md` | 模板 | 工作仓层模板（命令、体量判据、基准、自检、cwd）＋跨项目来历表 | §9 来历→工作仓层；语言绑定判据的落点 |
| `rules/templates/project_layer.md` | 模板 | 项目层模板（单项目命令、边界、专属来历、实测数字） | §3 来历→项目层；§4 实测基准 |

## 5. 条款 → 机制落点（只登记**可机器判**的条款）

措辞会变，机制不变。本表是「改规则时先看这里」的索引，不是规则正文的副本。

| 条款 | 约束什么 | 落点 | 判据方式 |
|---|---|---|---|
| `worker.md` §3.1／§3.1.1 文件规模与净降 | 单文件逻辑行 ≤300；历史超线文件不得增长 | `tools/module_size.py`（`LOGIC_TARGET=300`、`GROWTH_ALLOWANCE=30`、`size_baseline.BASELINE`） | rc≠0 即越闸；`--target` 列超线清单 |
| `worker.md` §3.1.0b 命名与注释 | 模块/函数 docstring 存在 | `tools/module_size.py --docstrings` | rc 0/1/2 |
| `worker.md` §4 交付顺序 | 评论是最后一步，发出后不得再改工作树 | `tools/delivery_check.py` | 交付前 rc=0 才发评论 |
| `worker.md` §4 交付必带 commit | 本地 commit，不 push | `git status` 显示 `ahead` | QA 用 `git log` 核 commit 存在 |
| `worker.md` §4 + §5 索引维护 | 改 `rules/**` 必须同步本文件 | 本文件 §1 | 见 §1 的 QA 判据 |
| `session_contract.md` §6 只用自己的身份 | 五段式首行、键名不冒用 | `markers.py` 解析首行；`tools/keyname_scan.py` | 缺标记/冒名 ⇒ 引擎拒收 |
| `session_contract.md` §9 规则正文不进测试断言 | 测试只断言机制 | `tests/test_rules_index.py` | 措辞断言扫描命中即红 |
| `pm.md` §3 派单唯一入口 | 一律走 `pm_dispatch`，禁止直调 `dispatch_cli` 派工 | `tools/pm_dispatch.py` | 链上状态 `created→checked→bound→dispatched` |
| `pm.md` §3.1 短令只写坐标 | 短令 ≤3 行、无「验收/边界/反例」小节标题 | `session_contract.md` §3.1 判据 | `grep -c "验收\|边界\|反例"` 命中即违规 |
| `qa.md` §5.1 退回必附 fix packet | 精确 `file:line` ＋ 可复制命令 ＋ 期望/实际 | `markers.py` 读 `fix_needed` | 缺三项 ⇒ SR 打回该结论 |
| `worker.md` §3 ＋ `qa.md` §3 全量归属与时机 | worker 交付前必跑全量（欠账小单豁免）；QA 起手后台起全量；PM 禁跑；同机只许一套 | `super_agent/full_suite_guard.py`（`ALLOWED_PREFIXES` 含 `wk-`／`qa-`，`DENIED_PREFIXES` 只含 `pm-`） | 撞锁拒绝启动；`pm-*` 一律拒绝 |
| `supervisor.md` §3 批准绑 hash | 批准必须绑 cid＋revision＋hash | `requirements approve` | `requirements.json` 无 `source_unverified` |
| `supervisor.md` §2.1 评论不等于送达 | 评论不产生帧，须另跑 dispatch | `ctx_gate` 的 `busy=`；`events.jsonl` 的 `task` 事件 | 两者之一为证 |
| `analyst.md` §4 需求包硬性内容 | `open_questions=[]` 才 READY；验收与反例不得为空 | `requirements validate/publish` | 非空校验 |
| `fail_loud.md` §2.2 容忍轮次 | 轮次上限与 ≤10 分钟取先到者 | `--max-failures`；`run.fatal` 的 `reason` | 两处默认值须一致 |
| `rotation.md` §0 新键带随机尾 | 日期形键会被白名单拒 | `rotation check` | 四项自检 |
| `newtrack_common.md` §2 命令时限 | >15 秒后台跑 | `session_contract.md` §8 三条判据 | 同指向任务 ≤1 个、间隔 >60 秒 |
| `engine_incremental_architecture.md` §四 | 纯函数/常量/数据类/独立工具类不得进超线文件 | `tools/delivery_check.py` 的 `pure_fn_in_big_file` | 普通模块 block、页面模块 warn |

## 6. 政策由来（前科）

P3-4 起，事故史、用户令日期、旧数字与长命令示例移入 `docs/maintainers/rule_origins.md`；
本文件只留条款 → 机制的映射。

| 事件 | 症状 | 处置 |
|---|---|---|
| `test_brief.py` 咬阅读清单 | 规则重构时被迫同步改测试 | 本单审计确认它现只造占位文件、不断言正文，无需改 |
| #175 r2「注释含失败二字」断言红 | 措辞进了断言，改注释就红 | 断言撤销，政策入 `session_contract.md` §9 |
| 本单审计（2026-12-03） | 全仓 `tests/` 对 `rules/` 的 18 份正文做逐字比对，命中 9 条 | 全部为路径常量、引擎标记与否定式，**无一条是条款措辞断言**；故本单以「防新增」为主 |

**结论**：咬文断言不是「待清的历史债」，而是**必须挡住的新增模式**。
守卫见 `tests/test_rules_index.py`，它扫描 `tests/` 源码，命中即红并指向本节。
