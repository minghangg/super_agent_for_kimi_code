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

三条判据，都能用命令验证（命令与实测输出见各分册的判据一节）：

1. **平台差异只在一处**：`grep -rn "os\.name\|sys\.platform" super_agent/ | grep -v platform_parts` 应为 0。
2. **数据源的 HTTP 出口只有两处**：读走 `github/client.py`，写走 `github/write_client.py`。两者之外的模块不自己拼 HTTP 请求。
3. **运行时的 API 出口只有两处**：直连走 `direct.py`，总线走 `bus.py`。其余模块经 `bus.py` 或 `dispatch_adapter.py` 取数。

## 目录骨架（新增，只有 Protocol）

```text
super_agent/datasources/__init__.py   # IssueSource / Comment / Marker 协议
super_agent/runtimes/__init__.py      # Runtime 协议
```

两份文件**只声明协议与适配壳，不含业务实现、不被任何现有模块导入**。现有模块一个 import 都不改，行为零变化。

**为什么只放协议**：把 `issue_cli` 搬进 `datasources/github/` 是一次大改，会动 21 个测试文件的导入面。先有协议、再有迁移，迁移时每一步都能对着协议核「这个函数属于源，还是属于编排」。

## 与既有扩展点的关系（重要）

`super_agent/launcher_parts/backends.py` 已经有 `SessionBackend`、`IssueBackend` 两个**只读**后端与它们的注册表（`SESSION_BACKENDS`、`ISSUE_BACKENDS`）。那是**给启动器页面读状态用的**，语义是「回答它是什么」，明确不允许「让它变成那样」。

本目录的协议是**另一件事**：`datasources` 的 `IssueSource` 描述**读写全套**的源，`runtimes` 的 `Runtime` 描述**建会话、投递、控制**。两者不是替代关系：

| 协议 | 语义 | 现有实现 |
|---|---|---|
| `launcher_parts.backends.SessionBackend` | 只读：会话是什么状态 | `KimiSessionBackend` |
| `launcher_parts.backends.IssueBackend` | 只读：单的规范键是什么 | `GitHubIssueBackend` |
| `runtimes.Runtime`（本单） | 读写：建会话、发、控制、归档 | Kimi Code 的各模块（见 runtimes.md） |
| `datasources.IssueSource`（本单） | 读写：列单、读评论、写评论 | GitHub 的各模块（见 datasources.md） |

**读侧已经有统一入口，写侧没有。** 这是三层里最需要补的一处，见 runtimes.md 的「现状边界」。

## 本轮的边界

- 不迁移任何代码：`issue_*`、`dispatch_cli`、`console` 保持原位。
- 不改任何现有模块的 import 关系。
- 骨架只放 Protocol 与文档字符串。
- 不加新依赖：只用标准库 `typing.Protocol`、`dataclasses`。
