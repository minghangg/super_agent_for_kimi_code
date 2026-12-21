# 运行时层：会话由谁执行

**现在是什么／边界在哪／加新的怎么加。**

## 一、现在是什么

**两个运行时已注册**：`kimi_code`（生产，包装八个方法）与 `claude_code`（P6-5 的第二实现，证明协议可扩展）。读侧已有统一入口（`bus.py`），写侧仍散在各处——这是本层最需要看清的一处。

> `claude_code` 的**真实往返未验证**：本机 `claude --version` 应答 2.1.209，但 `claude -p` 在 25 秒内无任何输出（交互式认证／信任门禁）。已验证的是形状：注册、`check_runtime()` 通过、四个缺席动词抛 `UnsupportedCapability`、未知名字拒绝而不是回退 Kimi（`tests/test_p6_5_second_runtime.py`）。

### 读侧：已经收敛

`super_agent/bus.py` 的模块文档字符串把定位写死了：**「所有读侧消费者（ctx / sess / monitor / 看门狗 / auto_approve / revive / dispatch）都经由这里取数，不再各自判断用哪条路。」**

三种模式（环境变量 `KIMI_BUS_MODE`）：

| 模式 | 行为 |
|---|---|
| `auto`（默认） | 先问 daemon，2 秒不通就直连 |
| `bus` | 强制走 daemon，不可用**报错**（对照实验用） |
| `direct` | 强制直连，完全不碰 daemon（对照实验用） |

降级判据不只看「通不通」：`bus_health()` 还要求 `ready=true`，否则「daemon 活着但数据面是空的」会被当成实时数据。降级事实由 `note_degraded()` 记一条，不是静默跳过。

读的公开面：`status`、`session_info`、`tasks`、`pending`、`sessions`、`events`、`list_envelopes`。四个模块导入它（`grep -n "import bus" super_agent/*.py`）：`console.py:47`、`monitor.py:21`、`ctx_gate.py:422`、`rotation.py:274`。

### 写侧：散在各处

| 动作 | 现在的落点 |
|---|---|
| 建会话 + warmup | `dispatch_cli.create_session()`（`dispatch_cli.py:530`） |
| 投递一轮 | `dispatch_cli.run_turn()`（`:845`）、`wait_rounds()`（`:809`） |
| 控制面 | `console.py`：`abort`／`send`／`steer`／`stop`／`tasks`／`pending`／`archive`／`takeover`／`restore`／`profile`／`cron` |
| 会话台账 | `sessions_ledger.py`、`session_ledger.py`、`session_broker.py` |
| 事件流 | `sess_events.py`（`emit()`、`read_events()`、`apply_state_dir()`） |

**写侧没有统一入口，实测分两档**（2026-12-06 现取）：

| 档 | 数量 | 文件 | 判法 |
|---|---|---|---|
| 代码里直连 Kimi API | **7** | `console.py`、`direct.py`、`dispatch_cli.py`、`monitor.py`、`sessions_ledger.py`、`stop_session.py`、`wss_bus.py` | AST 取非 docstring 的字符串常量，含 `api/v1` |
| 仅文档字符串提到 | 3 | `assignments.py`、`cron_report.py`、`engine_parts/archived_state.py` | 同上，命中的字符串全在 docstring 里 |

字面 `grep -rln "/api/v1/" super_agent/ --include="*.py"` 给出的是 **10**，把上面两档混在一起——**真正的写入口是 7 个**。另有一处不走 HTTP 路由形状但同样自建请求：`dispatch_cli.py:485` 的 `urllib.request.Request`（不经 `direct.py`）。

**全文只有 7 这个数**：代码里直连 7 个，另有 3 个只在文档字符串提到，合计 10 是字面 grep 值。本文件任何位置出现别的模块数，都是旧值漏改。收敛写侧是一次大改，**本单不做**，只把协议立住。

### 服务发现与凭据

`direct.server_base()` 调 `paths.server_base()`；`paths.py` 是唯一读 `KIMI_CODE_HOME`／`KIMI_SERVER`／`KIMI_SERVER_INSTANCES_DIR` 的地方。

`dispatch_cli` 另有一条候选链（`_candidates()`，`dispatch_cli.py:363` 起），优先级固定且注释写明「must not be reshuffled」：

1. `--port`
2. `KIMI_CODE_SERVER_PORT`（裸端口或完整 base URL）
3. `KIMI_SERVER`（经 `paths.env_base()` 解析，不在此重写）
4. `latest_instance()`（Desktop 随机端口，从实例文件读）
5. `DEFAULT_PORTS = (58627, 58628)`，首次使用时打一行 stderr 警告

判定候选「活着」的标准不是端口能连，而是 **`GET /api/v1/meta` 在 bearer token 下返回 `code=0`**——否则 8787 那种对任何请求都回 302 的服务会被当成 kimi server。

### 只读后端（启动器页面用）

`launcher_parts/backends.py` 的 `KimiSessionBackend` 只读两张盘上的映射表（`sessions.json`、`issue_sessions.json`），**没有网络客户端**，因此 `restore` 被声明为不支持而不是留空。注册表 `SESSION_BACKENDS = {"kimi": KimiSessionBackend}`。

它的语义与 `runtimes.Runtime` 不同：前者回答「会话现在是什么状态」，后者要求「建、发、控、归档」。**两者都要，不互相替代。**

## 二、边界在哪

### 属于运行时的

- **服务发现**：端口、实例文件、token 来源
- **会话生命周期**：建、warmup、投递、等待、steer、abort、归档、恢复
- **传输形态**：HTTP 路径与负载、WebSocket 帧（`wss_bus.py`、`direct.py` 的 `WSProbe`）
- **状态语义**：`busy` 是哪些字段的组合、`archived` 怎么判、`pending` 几种状态
- **模型与 effort**：`dispatch_catalog.py` 读 `config.toml` 并校验三元组

### 不属于运行时的

| 关注点 | 载体 | 为什么与运行时无关 |
|---|---|---|
| 会话键与角色归属 | `sessionkeys.py`、`charters` | 键名规则是本地命名纪律 |
| 谁可以建会话 | `allowlist`、`creation_mode` | 权限是本地策略 |
| 投递内容 | Issue 评论 + 短令 | 内容是编排的产物 |
| 卡死判定阈值 | `pm_stall`、看门狗配置 | 阈值是策略，不是传输能力 |
| 会话台账与事件流 | `sessions_ledger.py`、`sess_events.py` | 本地记录，与哪家服务无关（现状如此，见下面的迁移说明） |

**判据**：一段代码若出现 `/api/v1/`、`35608` 一类端口、`bearer`、`ws://`，它属于运行时。一段代码若只处理「给谁、发什么、发完等什么条件」，它属于编排。

### 两种「不支持」必须分开

`launcher_parts/backends.py` 的 `UnsupportedCapability` 文档字符串区分得很清楚：

- `UnsupportedCapability` = **契约答案**：这个后端永远没有这个能力，调用方可以据此换路。
- `NotImplementedError` = **进行中的 bug**。

新运行时缺某个能力时，抛前者，不要返回空集合。空集合读作「这里没有」，把「做不到」伪装成了「没有」。

### 契约检查（本单新增）

`super_agent/runtimes/__init__.py` 里的 `check_runtime(obj)` **按 `RUNTIME_METHODS` 逐方法 `callable(getattr(...))` 核形状**，不是 `isinstance`。`isinstance(obj, Runtime)` 会抛 `TypeError`——`Runtime` 没有 `@runtime_checkable`，理由同 `datasources`：那装饰器只比对方法名、不读签名，会把 `def send(self, text)` 判成合格。

**P6-3 起注册真实实现**：`RUNTIME_NAMES` 第一项是 `kimi_code`（`runtimes/kimi_code.py:KimiCodeRuntime`）。它**包装**现有函数，不重写 HTTP；`check_runtime()` 从此对真实对象作答，而不是对空注册表 vacuous 通过。缺席的名字由 `build_runtime()` 抛 `UnsupportedCapability`，绝不回退 Kimi——那会把一个项目的工作跑在别人的运行时上。

| 协议方法 | 包装的函数 | 失败语义 |
|---|---|---|
| `start_session` | `dispatch_cli.create_session`（`prompt` 非空再 `send`） | 没 sid ⇒ `RuntimeError` |
| `send` | `dispatch_cli.current_ordinal`＋`submit_prompt`＋`await_turn_start` | 未受理 ⇒ `RuntimeError`；`queued` 也会等到 `ordinal` 增长 |
| `wait` | `dispatch_cli.wait_rounds` | 超时是**结果**（`timed_out=True`），不是异常 |
| `steer` | `direct.steer` | 无活跃 turn ⇒ `RuntimeError` |
| `abort` | `direct.cancel_session` | 没停到东西 ⇒ `RuntimeError` |
| `archive` | `direct.archive_session`（自带 `results[].ok` 判据） | 未确认 ⇒ `RuntimeError` |
| `status` | `direct.status` | 空回答 ⇒ `RuntimeError` |
| `profile` | `dispatch_cli.apply_profile` | 一个轴都没给 ⇒ `ValueError` |

`base`/`token` 由 `dispatch_cli.discover_base`/`read_token` 解析一次，**本模块不拼任何 URL**（测试按 AST 扫描常量钉住）。

**P6-5 起注册第二个实现**：`runtimes/claude_code.py:ClaudeCodeRuntime`，`provider = "claude_code"`。

| 协议方法 | 实现 | 失败语义 |
|---|---|---|
| `start_session` | `claude -p --session-id <uuid>` | 回来的 id 与请求的不一致 ⇒ `RuntimeError` |
| `send` | `claude -p --resume <uuid> <text>` | 非零退出／非 JSON ⇒ `RuntimeError`；空 turn ⇒ `ValueError` |
| `wait` | `--print` 同步返回，无事可等 | 超时预算为 0 ⇒ `{"timed_out": True}`（结果，不是异常） |
| `status` | id 形态自证（UUID 属于本运行时） | 空串或 Kimi 形状的 id ⇒ `RuntimeError` |
| `steer`／`abort`／`archive`／`profile` | 不实现 | 一律 `UnsupportedCapability("claude_code:<verb>")` |

- **Engine／PM／IssueSource 零改动**：`ProjectSpec.agent_runtime` 点名即可，`build_runtime()` 按名字取实现。
- **两套身份不混用**：Kimi 是 `session_<uuid>`，Claude 是裸 UUID；跨运行时的 id 会被 `status` 拒绝，所以不可能把一边的会话派到另一边。
- **诚实标注**：真实往返**未验证**——本机 `claude -p` 在 25 秒内无任何输出（认证／信任门禁，不是协议应答）。已验证的是注册、契约形状、四个缺席动词的显式拒绝、未知名字不回退 Kimi。

## 三、加一个新的怎么加

以 Claude Code 为例。

1. **先实现读，再实现写。** 读侧已经有 `bus.py` 这个闸门：新运行时要么自己当 daemon 供 `bus` 取数，要么让 `KIMI_BUS_MODE=direct` 指向新实现。**先让 `status`／`sessions`／`events` 三个读方法通**，页面与看门狗就能用。
2. **服务发现单独一层。** 不要在每个调用点拼 URL。参照 `paths.py`：一个模块回答「base 在哪、token 在哪」，其余模块只问它。
3. **活着的判据要能被伪服务区分。** `dispatch_cli.discover_base()` 之所以要求 `/api/v1/meta` 返回 `code=0`，是因为别的服务也会占端口并回 200/302。新运行时的「这是我吗」必须有一个可判定的回答。
4. **写侧先只做三件事**：建会话、投一轮、等这一轮结束。steer／abort／归档可以声明为 `UnsupportedCapability`，但**必须抛错**，不许静默空转。
5. **登记能力，不登记愿望。** 若该运行时有只读后端，加进 `launcher_parts/backends.py` 的 `SESSION_BACKENDS`；整条写链路可用后，按下面是迁移路径。
6. **跑契约检查。** `check_runtime(new_runtime())` 必须过。

### 迁移路径（本单不做，只写清）

| 步 | 动作 | 判据 |
|---|---|---|
| 1 | `runtimes/__init__.py` 定义 `Runtime` 协议（**P6-1 完成**） | 协议可 import、ruff 干净 |
| 2 | `runtimes/kimi_code.py` 包装八个方法，`RUNTIME_NAMES` 注册它（**P6-3 完成**） | `check_runtime()` 对真实对象通过；八方法调用面有测试 |
| 3 | 删掉设计期的死层（**P6-4 完成**）：`dispatch_adapter` 的八个动词全部返回 `unsupported_verb`，生产零调用者，已整模块删除；归档只剩 `engine_parts/archive` 一个后端 | 生产调用方不经任何永久失败的 facade |
| 3b | 调用点逐步改走 `build_runtime()`（**未开工**） | 每个生产调用方都经运行时对象；旧入口只到停止式切换 |
| 4 | 目录搬迁（`bus`／`dispatch_cli`／`console` 的读面与控制面） | 三个大模块的导入面不变 |

**为什么第 3、4 步不在本单**：要动 `bus`／`dispatch_cli`／`console` 三个大模块的导入面，且 `dispatch_cli`、`console` 都超 300 逻辑行；按 `worker.md` §3.1.1 改它们要边改边打扫，属独立一单。本单只交付「有对象可注册」和「注册了」。

### 反例（会被退回的写法）

| 写法 | 为什么不行 |
|---|---|
| 新运行时缺能力时 `return None` | 「没有会话」与「拿不到状态」混成一个答案 |
| 每个调用点自己拼 `http://127.0.0.1:PORT` | 服务发现散落，换端口要改 N 处 |
| 用端口能连当作「这是我的服务」 | 8787 那类服务会占端口并回 302 |
| 在 `bus.py` 里为第二家加 `if provider ==` 分支 | 读侧统一入口重新变成分流点 |
| 先写文档说「已支持」再补实现 | 本层现状是写侧未收敛，文档必须照实写 |

### 现状的诚实话

- **读侧可替换**：`bus.py` 是唯一入口，换实现改一处。
- **写侧不可替换**：**7 个模块**各自说话（另 3 个只在文档字符串提到），换运行时是逐个改。
- **有生产实现**：`kimi_code` 已注册并包装八个方法；`ProjectSpec.agent_runtime` 默认 `kimi_code`，随子配置下发。
- **死层已删**：`dispatch_adapter`（八个动词全部 `unsupported_verb`）已于 P6-4 整模块删除；它的两个专用配置键 `engine.dispatch.console`、`engine.contract_path` 一并退场，会话契约改由 `charters.contract_file` 唯一回答。
- **调用点尚未全改**：`dispatch_cli`／`console` 仍是生产入口，运行时对象是并行可用的第二入口；把它们改成唯一入口需要动三个超大模块，属独立一单。
