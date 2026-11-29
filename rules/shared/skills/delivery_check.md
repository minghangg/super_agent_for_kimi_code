---
name: delivery-check
description: |
  Worker 交付前自检。写完本地交付评论草稿后，用这个跑一遍，确认交付声明与仓库事实一致，
  再发 issue 评论。抓的是「QA 能秒级反驳、但 worker 没自查」的形态：纯函数写进超线文件、
  超线文件行数增长、改了源文件没改测试、交付缺必需字段、引用的反例脚本不存在或过期、
  改了 Issue 边界明写「不改」的文件、隐私门禁红。
  Use whenever you are a worker about to post a 完工 delivery comment, or a PM/QA
  wanting to know what the pre-delivery check would say about someone's delivery.
---

# delivery-check

交付前自检。**只读**，不改代码、不改仓库。

## 为什么有这一步

2026-11-29 一天里两次 QA 退回，**都能在交付前用机器一秒查出**：

| 单 | 退回原因 | QA 耗时 | 修复耗时 |
|---|---|---|---|
| #148 | 新增纯函数写进已超 300 行的文件 | 17 分 | 2 分 |
| #146 | 交付声称「反例成立」，实际不成立 | 16 分 | 5 分 |

**QA 花的时间是修复的 3–8 倍。** 这个 skill 把这些检查前置到交付前。

## 怎么跑

```bash
cd D:/github/super_agent_for_kimi_code

python tools/delivery_check.py --issue <单号> --base HEAD~1 \
    --comment-file D:/temp_safkc/iss<单号>_delivery_<日期>.md \
    --issue-body-file D:/temp_safkc/iss<单号>_body.md
```

| 参数 | 用途 |
|---|---|
| `--issue N` | 单号，只用于提示 |
| `--base <ref>` | 对比基准，默认 `HEAD~1`；首版用 `origin/main` |
| `--comment-file` | 交付评论草稿。**不给则跳过文本类检查（检查 4／5）** |
| `--issue-body-file` | Issue 正文，用于「不改 x」边界检查（检查 6） |
| `--changed <path>...` | 显式指定改动文件，不给则从 `git diff` 推 |
| `--no-privacy` | 跳过 privacy_gate（它较慢，约 2 秒） |
| `--json` | 机器可读 |

**退出码**：

| rc | 含义 | 该怎么做 |
|---|---|---|
| `0` | 全过 | 直接发交付评论 |
| `1` | **有阻断项** | **必须先修，不许发** |
| `2` | 只有警告项 | 逐条在交付里回应「为何接受」，然后可以发 |

## 七条检查

| # | 检查 | 代码 | 级别 |
|---|---|---|---|
| 1 | 新增纯函数写进超 300 逻辑行文件 | `pure_fn_in_big_file` | **普通模块 block／页面模块 warn** |
| 2 | 超线文件行数增长超容差 30 | `big_file_grew` / `big_file_grew_code` | block / warn |
| 3 | 改了源文件没改测试 | `no_test` | warn |
| 4 | 交付缺必需字段（七项） | `missing_field:<名>` | warn |
| 5 | 引用的反例脚本不存在／过期 | `ce_script_missing` / `ce_script_stale` | block / warn |
| 6 | 改了 Issue 边界写「不改」的文件 | `forbidden_file_touched` | block |
| 7 | 隐私门禁红 | `privacy_gate_red` | block |

## ★ 页面模块为什么只给告警（用户 2026-11-29 令）

**原话：「页面文件是要宽松的，所以只能给告警，最后用 worker 来判断。」**

实测依据：`workbench_ui_projects_page.py` 的 13 个顶层函数**全部 `uses_self=False`**——页面模块里每个函数天然都是纯函数。若照「纯函数不许进超线文件」硬判，该文件一过 300 行，这 13 个函数会被**一次性全判违规**，而它们是模块的正常形态。

**怎么判定「是页面模块」**（`is_page_module()`，读 AST 不读文件名）：

- 模块顶层**没有 class**，且
- 满足以下任一：导入了 `html`，或定义了模块级多行字符串常量

实测命中：`workbench_ui_style.py`（1 行逻辑 + 198 行 CSS）、`at_style.py`、`workbench_ui_home_page.py`、`workbench_ui_page.py`。

**判错方向是安全的**：把数据读取模块（如 `workbench_ui_projects.py`，不渲染）判成普通模块，只会更严；把页面模块判成普通模块才会误伤——所以判据偏保守（要求「无 class」这个强条件）。

## 它抓不到什么（**必须知道，否则会误以为可以不做 QA**）

| 抓不到 | 谁负责 |
|---|---|
| 功能正确性 | QA 独立复跑 |
| 反例声明**输出**是否符合事实 | QA（本工具只验脚本存在与新鲜度） |
| 设计是否合理 | PM／QA |
| 跨模块影响 | QA 全量测试 |
| #146 那条「反例 5 不成立」 | QA 真跑 `once` 才能发现 |

**这个 skill 的价值是减少无意义的 QA 轮次，不是取消 QA。**

## 与其他工具的关系

| 工具 | 关系 |
|---|---|
| `tools/module_size.py` | **复用**：`logic_lines`／`BASELINE`／`GROWTH_ALLOWANCE`／`LOGIC_TARGET`，数字与交付里报的一致 |
| `tools/privacy_gate.py` | **直接调**，不重写 |
| `tools/verify_counterexamples.py` | **不重复**：它验的是引擎自身语义（ISS-20 的 5 个固定反例），不是 worker 交付里声明的反例 |
| `.github/workflows/ci.yml` | **互补**：CI 在 push 后跑，本工具在交付前跑 |

## 典型输出

```
阻断（1）— 必须先修:
  [pure_fn_in_big_file]  super_agent/engine.py:4184
      新增纯函数 _probe_pure() 写进 3479 逻辑行文件
      → 搬到新模块；超线部分也要拆（worker.md §3.1）
警告（1）— 交付里逐条回应为何接受:
  [no_test]
      改了 5 个源文件但没改任何测试
```

```
全过：无阻断项、无警告项。
```

## 测试

```bash
python -m pytest tests/test_delivery_check.py -q    # 21 条
```

测试里最要紧的一组是 `Severity`——**同一个纯函数，普通模块判 `block`、页面模块判 `warn`**。
