# 架构梳理：三层扩展点

本页回答一个问题：**想加一个新平台、新数据源、新 agent 运行时，代码该落在哪。**

三层各有一道明确的边界，边界内是「可替换的实现」，边界外是「不随替换而变的编排逻辑」：

```text
                    ┌──────────────────────────────────────────┐
                    │  编排层（不属于三层，不随替换而变）        │
                    │  engine / assignments / requirements /    │
                    │  markers / issuekey / flow                │
                    └───────────────┬──────────────────────────┘
                                    │ 只经公开接口
        ┌───────────────────────────┼───────────────────────────┐
        │                           │                           │
┌───────▼─────────┐      ┌──────────▼──────────┐     ┌──────────▼──────────┐
│ 平台 platform    │      │ 数据源 datasource    │     │ 运行时 runtime       │
│ 「这台机器怎么跑」│      │ 「单和评论从哪来」    │     │ 「会话由谁执行」      │
├─────────────────┤      ├─────────────────────┤     ├─────────────────────┤
│ platform_parts/ │      │ github/  （读）      │     │ direct.py  （直连）   │
│  detect          │      │ issue_transport （写）│     │ bus.py     （总线优先）│
│  filelock        │      │ issue_cli    （命令） │     │ dispatch_cli（建/发）  │
│  memory          │      │ issue_prefix （首行） │     │ console.py （控制）    │
│  procs           │      │ markers      （标记） │     │ sess_events（事件）    │
│  subproc         │      │ issuekey     （键）   │     │ sessions_ledger（台账）│
├─────────────────┤      ├─────────────────────┤     ├─────────────────────┤
│ 加 macOS：见     │      │ 加 Obsidian：见      │     │ 加 Pi/Claude：见      │
│ platforms.md    │      │ datasources.md      │     │ runtimes.md          │
└─────────────────┘      └─────────────────────┘     └─────────────────────┘
```

## 三份文档

| 文档 | 回答 | 现状载体 |
|---|---|---|
| [platforms.md](platforms.md) | 哪些代码必须经 `platform_parts`，哪些可以直接用标准库 | `super_agent/platform_parts/`（5 个模块，12 个导入方） |
| [datasources.md](datasources.md) | 一个 Issue 源要满足什么，GitHub 现在怎么映射 | `super_agent/github/`（读）、`issue_transport.py`（写）、`issue_cli.py`（命令） |
| [runtimes.md](runtimes.md) | 一个 agent 运行时要实现什么，Kimi Code 现在怎么映射 | `direct.py`、`bus.py`、`dispatch_cli.py`、`console.py` |

## 「可替换」怎么从目录看出来

三条判据，都能用命令验证。**每条都跟着实测值，写「应为 0」而实际不为 0 的判据等于没有判据**（#206 r2 退回原因之一）：

1. **平台差异只在一处**：代码形态口径应为 0。

   ```bash
   grep -rn "os\.name ==\|os\.name !=\|sys\.platform\|platform\.system()" super_agent/ \
     --include="*.py" | grep -v platform_parts | grep -v __pycache__
   ```

   **实测 0 行**。注意字面 `grep "os\.name\|sys\.platform"` 在同一时刻是 **2 行**，两条都在 `at_cli.py`／`pidlock.py` 的文档字符串里叙述「本模块不再判断平台」，不是判断点。口径差异与逐行依据见 [platforms.md](platforms.md) 的「现状守卫」。

2. **数据源的 HTTP 出口只有两处**：读走 `github/client.py`，写走 `github/write_client.py`。两者之外的模块不自己拼 HTTP 请求。

   核法：

   ```bash
   grep -rn "api\.github\.com" super_agent/ --include="*.py" | grep -v __pycache__
   ```

   **实测 3 行**：`github/source.py:21`、`issue_transport.py:36` 各定义一个 `API` 常量并实际使用；`issue_cli.py:66` 是**死常量**（同文件只有 `:634` 的 f-string 里出现「GitHub API」字样，不是引用）。写请求实际都经 `issue_transport._call/_call_raw` → `write_client`，没有第三个出口。死常量属既有问题，本单不删（删它超出「文档＋协议」范围）。

3. **运行时的读侧已收敛，写侧没有**：读走 `bus.py`（唯一入口），直连走 `direct.py`；**写侧散在各处**——实测 7 个模块在代码里直连 Kimi API，另有 3 个只在文档字符串提到。**不要**把第 3 条读成「运行时层已完成收敛」。逐项清单与原因见 [runtimes.md](runtimes.md) 的「现状的诚实话」。

## 目录骨架（新增，只有 Protocol）

```text
super_agent/datasources/__init__.py   # 4 协议：IssueSource / IssueWriter / Comment / Marker
super_agent/runtimes/__init__.py      # 2 协议：Runtime / SessionRef
```

两份文件**只声明协议与适配壳，不含业务实现、不被任何现有模块导入**。现有模块一个 import 都不改，行为零变化。

**为什么只放协议**：把 `issue_cli` 搬进 `datasources/github/` 是一次大改，会动 27 个测试文件的导入面。先有协议、再有迁移，迁移时每一步都能对着协议核「这个函数属于源，还是属于编排」。

## 与既有扩展点的关系（重要）

`super_agent/launcher_parts/backends.py` 已经有 `SessionBackend`、`IssueBackend` 两个**只读**后端与它们的注册表（`SESSION_BACKENDS`、`ISSUE_BACKENDS`）。那是**给启动器页面读状态用的**，语义是「回答它是什么」，明确不允许「让它变成那样」。

本目录的协议是**另一件事**：`datasources` 用 `IssueSource`（读）＋ `IssueWriter`（写）描述一张单的读写全套，`runtimes` 的 `Runtime` 描述**建会话、投递、控制**。两者不是替代关系：

| 协议 | 语义 | 现有实现 |
|---|---|---|
| `launcher_parts.backends.SessionBackend` | 只读：会话是什么状态 | `KimiSessionBackend` |
| `launcher_parts.backends.IssueBackend` | 只读：单的规范键是什么 | `GitHubIssueBackend` |
| `runtimes.Runtime`（本单） | 读写：建会话、发、控制、归档 | **无单一实现**；能力散在 `dispatch_cli`／`console`（见 runtimes.md） |
| `datasources.IssueSource`（本单） | **只读**：列单、读评论、翻页、`flow`、`issue_state` | `github/source.py` 的四个源 |
| `datasources.IssueWriter`（本单） | 写：评论、关单 | `issue_transport` → `github/write_client.py` |

**读侧已经有统一入口，写侧没有。** `IssueWriter` 只是给写侧命名，`issue_transport` 仍是实际落点；`Runtime` 同理。这是三层里最需要补的一处，见 runtimes.md 的「现状边界」。

## 本轮的边界

- 不迁移任何代码：`issue_*`、`dispatch_cli`、`console` 保持原位。
- 不改任何现有模块的 import 关系。
- 骨架只放 Protocol 与文档字符串。
- 不加新依赖：只用标准库 `typing.Protocol`、`dataclasses`。
