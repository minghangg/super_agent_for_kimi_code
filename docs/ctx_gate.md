# ctx 门禁阈值：六个数字，一份配置

派单前 `ctx_gate` 会看一眼目标会话的上下文占用，超过某条线就拒派。**这六条线是配置，不是代码**
（#173）。未配置即出厂值，行为与本单之前一字不差。

## 怎么改

写进工作台的 `agent.json`（`ctx_gate` 节本来就有，`ledger_file` 就在里面）：

```json
{
  "ctx_gate": {
    "ledger_file": "D:/my_workbench/data/ledger.jsonl",
    "thresholds": {
      "oneshot_refuse": 0.35,
      "refuse": 0.60,
      "pm_warn": 0.40,
      "pm_refuse": 0.50,
      "handoff": 0.75,
      "force_hard": 0.90
    }
  }
}
```

**只写要改的那一项即可**，其余取默认。路径用 `SAFKC_AGENT_CONFIG` 指到别的文件也认。

## 六条线是什么

| 键 | 默认 | 作用对象 | 到了会怎样 |
|---|---|---|---|
| `oneshot_refuse` | 0.35 | 一次性 worker / QA | 不再派新活，另起新会话。**`--force` 也越不过**（新会话比强派便宜） |
| `refuse` | 0.60 | 长命角色 | 拒派，先交接再派（`rc=4`） |
| `pm_warn` | 0.40 | `pm-` 系 | 预警，开始准备交接档，仍放行 |
| `pm_refuse` | 0.50 | `pm-` 系 | 拒派（`rc=4`）。PM 的 60 线降到 50 是 2026-11-14 的令 |
| `handoff` | 0.75 | 所有长命 | 强制交接，必须先写交接档换会话（`rc=5`） |
| `force_hard` | 0.90 | 所有会话 | 硬顶，连 `--force` 也不放行（`rc=6`） |

PM 那两条只对 `sessions.json` 里键名以 `pm-` 开头的长命会话生效，判断依据是会话自身的键名，
不是调用方传的 `--role`。

**改线不改判定顺序。** 分支顺序仍是 硬顶 → 交接 → 一次 35 → PM 拒绝 → 60 → PM 预警。
把线配成互相矛盾的值不会让门禁换一条路走，只会被判为非法。

## 非法值会吵

启动即往 stderr 打一行 WARN，然后回退默认值，**不会崩、也不会静默采用**：

```text
[ctx-gate] WARN ctx_gate.thresholds.refuse=1.5 不是 0 到 1 之间的数；回退默认 0.6
```

| 情况 | 处置 |
|---|---|
| 整节不存在 / 某个已知键不存在 | 静默取默认（这才是「未配置」） |
| 不是数字（含 `true`）或不在 0–1 | 该项 WARN + 回退，其余项照常生效 |
| `thresholds` 不是对象 | WARN 一行，整节取默认 |
| **键名拼错**（如 `handof`） | WARN 一行，列出可用键名；该键忽略，其余照常 |
| 两条线交叉（见下） | WARN 每一对 + **整节**回退默认 |

**「没配」与「配错」是两件事。** 前者没有配置，后者配置了但没生效——后者必须吵，
否则你以为 0.70 生效了，实际门禁一直用 0.75，没有任何人被告知。

交叉检查是四对，都必须**严格**小于：`oneshot_refuse < handoff`、`refuse < handoff`、
`pm_warn < pm_refuse`、`handoff < force_hard`。相等也算交叉——相等会让矩阵里的一个分支
永远被另一个吃掉。

整节回退而不只回退一对，是因为**一对里分不出哪个是笔误**：`refuse=0.80, handoff=0.70`
既可能是 `refuse` 写大了，也可能是 `handoff` 写小了。留一半在用，读的人就无法判断当前
到底哪条线生效。

## 自检与页面

```bash
python -m super_agent.ctx_gate --self-test     # 判定矩阵（出厂值下的 35 条断言）
```

`--self-test` 证明的是**默认值下的矩阵**，它先在默认值上跑；配置生效由
`tests/test_ctx_gate_thresholds.py` 覆盖（解析 / 判定帧 / CLI 三个层次）。

配置页的「阈值」表显示**生效值**、默认值、来源（配置／默认），非法项在说明列直接给出原因
（`workbench_ui_config_view.thresholds`）。该页只读：改值请在 `agent.json` 里改。

## 代码位置

| 职责 | 模块 |
|---|---|
| 默认值、解析、校验、WARN 文案 | `super_agent/ctx_gate_thresholds.py` |
| 判定矩阵（读模块级六个数） | `super_agent/ctx_gate.py` |
| 矩阵自测断言 | `super_agent/ctx_gate_selftest.py` |
