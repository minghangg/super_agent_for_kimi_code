# 架构：一张图与五条入口

本页只做导航。**模块清单、公开符号、谁导入谁、插件点，全部在生成的地图里**：
[module_map.md](module_map.md)（由 `tools/architecture_map.py` 从 AST 生成，`--check` 判过期）。
本页不写任何会过期的数字。

```text
        launcher（一个进程、一把锁、一个事件循环）
           │ 组件在 runner 里跑；每轮是一个 Engine 轮次
           ▼
     ┌─────────────────────────────────────────────────────────┐
     │ Engine       一轮：读事件 → 去重 → 裁决 → 记账 → 至多一个动作 │
     ├─────────────────────────────────────────────────────────┤
     │ ProjectSpec  一个项目解释一次：目录、规则、模型、凭据       │
     ├─────────────────────────────────────────────────────────┤
     │ Store        运行态：index / events / outbox / cursor      │
     └─────────────────────────────────────────────────────────┘
           │ 只经公开接口
     ┌─────┴──────────────┬──────────────────────┬──────────────┐
     │ datasource          │ runtime              │ platform      │
     │ 「单和评论从哪来」   │ 「会话由谁执行」      │ 「这台机器怎么跑」│
     └────────────────────┴──────────────────────┴──────────────┘
```

## 五条入口

| 想做什么 | 从这里进 | 下一跳 |
|---|---|---|
| 改启动、组件编排、停机 | `super_agent/launcher.py`（宿主）、`runner.py`（组件宿主） | [module_map.md](module_map.md) 的 `launcher_parts`／`runner_parts` 段 |
| 改单项目轮次 | `super_agent/engine.py` 的 `Engine`；轮次细节在 `engine_parts/` | 地图的 `engine_parts` 段。`ProjectProcess`（每项目一个进程）属 P5，**尚未落地**，今天仍是单进程 `Engine` |
| 改状态、迁移、outbox | `super_agent/store.py`；选根与迁移见该模块文档字符串；outbox 状态机在 `super_agent/store_outbox.py` | 地图里搜 `store` 前缀的模块 |
| 改项目配置的解释 | `super_agent/project_spec.py` 的 `spec_from_entry` | `allowlist.py`（项目表）、`agent_config.py`（私有层） |
| 加数据源／运行时／平台 | `super_agent/datasources/`、`super_agent/runtimes/`、`super_agent/platform_parts/` | 三份深入文档见下 |

## 三条扩展路径的深入文档

| 路径 | 文档 | 回答 |
|---|---|---|
| 加平台 | [platforms.md](platforms.md) | 哪些代码必须经 `platform_parts`，哪些可直接用标准库；新平台落在哪 |
| 加数据源 | [datasources.md](datasources.md) | 一个 Issue 源要满足什么；GitHub 现在怎么映射 |
| 加运行时 | [runtimes.md](runtimes.md) | 一个 agent 运行时要实现什么；Kimi Code 与 Claude Code 现在怎么映射 |
| 将来加源（**仅设计，未实施**） | [future_sources.md](future_sources.md) | 再接一个 Issue 真源之前必须先回答的五条；Obsidian 只有前置条件，没有实现 |

## 三条硬规矩

1. **扩展点只有一处。** 平台差异在 `platform_parts/`；源的读写形状由 `datasources` 的协议描述；运行时的操作由 `runtimes` 的协议描述。协议是描述，不是迁移承诺。
2. **`__init__.py` 的 `__all__` 是公开契约。** 没进 `__all__`、以 `_` 开头的成员不是新调用契约。
3. **数字归地图。** 本页出现行数、符号数、导入方个数即为错误——它们由生成器回答。
