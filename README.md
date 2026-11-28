[English](README.en.md) | [中文](README.md)

# super_agent_for_kimi_code

> **给「一个人同时跑好几个 AI 编码项目」的人：一个调度器 ＋ 一层外置记忆。**
> 你需要的不是更大的上下文窗口，而是让不该待在上下文里的东西搬出去。
> [Kimi Code CLI](https://github.com/MoonshotAI/kimi-code) 的周边工具，非官方，与 Moonshot AI 无关。

---

## 问题，一段话说完

你是一个人，手上好几个项目。每个项目都有 AI 会话在写代码、有会话在复核、有会话在决定下一步做什么。它能跑 —— 直到某天跑不动了。

决定下一步的那个会话，一天到晚在把结果从这儿搬到那儿。你自己最上层的那个会话，被项目细节塞满，不得不重启。而重启之后，除了你能重新打一遍的东西，它全忘了。

上限不在模型。**上限是一个人同一时间能装进脑子里的量。**

## 这个项目做什么

两件事，只有两件：

1. **程序搬纸。** worker 交付之后，一个确定性的状态机 —— 纯代码，不经过模型 —— 决定下一步通知谁。只有真的需要判断的地方才问模型。
2. **记忆住在 Issue 里，不住在会话里。** 需求、任务书、交付、复核结论、决定，都记在能搜到的地方。重启的会话读一份短简报加几个引用就能接着干。

仓库里其他一切，都是从这两条推出来的。

### 两个值得争一争的主张

**主张一 —— 你不需要更大的上下文窗口。** 窗口溢出不是因为太小，是因为**装了不该装的东西**。做大它，既推迟溢出，又让每一轮更贵 —— 窗口里的东西每一轮都要重读。把项目细节搬出去，只留意图、授权、未决事项。见 [07](docs/design-philosophy/07-perpetual-context.zh.md)。

**主张二 —— 单个 agent 不需要聪明。** 蚂蚁脑子极小、没有地图、没有计划，可蚁群能跨地形集体迁徙、能把觅食力量分配到多个食物源。进化优化的是**蚁群**，不是蚂蚁。让每个 agent 保持窄，把智慧放进互动规则和持久记录。见 [07 §3.2](docs/design-philosophy/07-perpetual-context.zh.md)。

## 60 秒看懂

| | |
|---|---|
| **角色要薄** | 强 AT 前置澄清需求；PM 只按结构化策略调度，不重写需求、不重新判断 QA 开关。 |
| **流转是代码** | 「这次交付现在该送复核」是一条规则，不是一次判断。状态机免费执行，而且不会累。 |
| **记忆是记录** | Issue 是长期真源。本地索引是可重建的缓存 —— 删掉它会自己长回来。 |
| **换血是常规操作** | 因为没有任何有价值的东西只活在会话里，扔掉一个会话很便宜。这才是长期工作能成立的原因。 |

```text
  you ──► supervisor  （长命，上下文很小：意图 · 授权 · 仲裁）
              │
     ┌────────┼────────┐
     ▼        ▼        ▼
   PM (A)   PM (B)   PM (C)      每个项目一个
     │        │        │
     ▼        ▼        ▼
 worker→QA worker→QA worker→QA   一次性、隔离、干完即归档
     │        │        │
     └────────┼────────┘
              ▼
        Issue ＝ 持久记录
        需求 · 任务书 · 交付 · 复核结论 · 决定

  引擎（纯代码）在这些框之间搬东西；
  它从不判断活干得好不好。
```

## AT 前置需求模式

AT 模式下，开发从已批准的需求版本开始：AT 通过本地网页一轮问一个问题，用户点击选项、补充并确认；supervisor 批准精确 revision/hash；PM 只运行确定性路由。旧交付、旧 QA、旧问卷和旧 outbox 不能推进新版本。

```bash
python -m super_agent.at serve start --allow-send
python -m super_agent.at start --role supervisor --project <项目> --issue <n> --cwd <项目仓>
python -m super_agent.requirements approve --role supervisor --project <项目> --issue <n> --session-key <supervisor 键名>
```

完整需求 schema、用户操作、T1/T2 路由和回退见 [AT 操作手册](docs/at_mode.md)。公开配置默认 `at_mode=false`。

## 想试

依赖只有 `pyproject.toml` 里写的那几个：Python **3.10 或更新**、`aiohttp`（只给 GitHub HTTP 客户端用）、Windows 上再加 `tzdata`（`zoneinfo` 要它才能解析 `Asia/Shanghai`）。装一次：

```bash
python -m pip install -e .
```

不装会直接停在 `ModuleNotFoundError: No module named 'aiohttp'` —— 它在导入期就要在，不是可选的加速库。

### 从 0 到盯住你的第一个 issue

六步。每步都写了「你应该看到什么」，不符时看括号里指的那一节。

**1. 克隆并安装。** 先自己看一眼 `python -V`：要求就是 `pyproject.toml` 的 `requires-python`，即 3.10 及以上。

```bash
git clone <this repo> && cd super_agent_for_kimi_code
python -m pip install -e .
```

看到 `Successfully installed … super-agent-0.1.0`（前面还会列它带来的 `aiohttp` 等包）即可。（装不上：多半是 Python 低于 3.10，或 pip 没写进 PATH。）

**2. 先跑一次体检。** 这一步不需要任何凭据。

```bash
python -m super_agent.cli doctor
```

看到若干 `[OK]` 行，末行 `result: ok`，退出码 0。`bus` 项报 `unreachable: timed out` 也不代表坏了，见下文「三件容易误会的事」。（哪一项不对：看该行右侧的检查名，每行自带一句人话解释；检查表在 `super_agent/engine_parts/doctor.py`。）

**3. 告诉它盯哪个仓库。** `config/allowlist.json` 出厂是空的 `{"projects": {}}`，这不是装错了，是**故意留给你填**：它决定引擎能碰哪个项目、哪张单、哪个动作。

```bash
cat > config/allowlist.json <<'EOF'
{"schema_version": 1,
 "defaults": {"mode": "observe", "creation_mode": "pm_created"},
 "projects": {
  "my-project": {"repo": "yourname/yourrepo", "cwd": ".",
                 "mode": "observe", "creation_mode": "pm_created",
                 "issues": [1], "actions": ["collect", "reconcile"],
                 "max_active_writers": 1, "roles": ["worker", "qa"], "at_mode": false}}}
EOF
python -m super_agent.cli doctor
```

`config` 行应变成 `allowlist ok projects=['my-project']`。填错（缺 `schema_version`、`repo` 不是 `owner/name`）会看到 `[FAIL] config-bad: allowlist … ` 并以 rc=1 结束，不会静默跳过。之后怎么办取决于有没有上一份好副本：有就继续用上一份（`still using the previous copy`），没有就什么都不允许。字段含义见 `config/sample.allowlist.json`。

**4. 给它一个真数据源。** 默认 `source=none`，什么都不读。读 GitHub 需要 token 和一份最小引擎配置：

```bash
export GITHUB_TOKEN=<你的只读 token>
cat > safkc.json <<'EOF'
{"github": {"source": "live", "repo": "yourname/yourrepo"}}
EOF
```

token 需要什么 scope 见 [docs/auth.md](docs/auth.md)；不要把它写进任何被跟踪的文件。

**5. 跑一轮，看它读到了什么。**

```bash
python -m super_agent.cli once --mode observe --source live --config safkc.json
```

看到一行 `mode=observe issues=N new_comments=M processed=M needs_person=… external_actions=0`：`issues` 是读到的单数，`new_comments` 是本轮读到的评论数（第一轮会把历史全算一遍），`external_actions=0` 是设计——observe 一个外部动作都不做。

缺 `github.repo` 会以 rc=1 结束并打 `warning: issues: SourceError: github.repo must be 'owner/name' for source=live`，不会假装跑过了。

**6. 让它持续跑，只看「什么需要人」。**

```bash
python -m super_agent.cli run --mode observe --source live --config safkc.json
python -m super_agent.cli reporter --out status.html      # 另开一个终端
```

`run` 每轮打一行 `round=N ok=observe …`；`status.html` 是自包含页面，浏览器打开即可。想让它真做事，把 `--mode observe` 换成 `assist`，并在 allowlist 里放行动作——在那之前它只计算。

白名单拒绝长这样：`project 'nope' not allowlisted`、`issue #2 not allowlisted (observe only; write permission is never inherited)`。它们是可见的，不是静默丢弃。

### 三件容易误会的事

**`bus` 是可选的。** 它是 WSS 事件总线（`super_agent.wss_bus`），用来自动唤醒会话。没有它 `observe` 模式照常工作：实测总线端口关掉时，`once` 与 `run --mode observe` 都照常 `rc=0` 跑完每一轮，只有 `doctor` 的 `bus` 项会报 `[FAIL] bus-down … unreachable: timed out`。这一项 FAIL 不影响前五分钟体验；需要自动唤醒时再起 daemon：`python -m super_agent.wss_bus --daemon`（`--status` 看状态，`--install-autostart` 开机自启）。

**`new_workbench/` 是可选的。** 它是工作台目录（放运行态、会话台账、私有配置）。safkc 没有它也能跑——`git clone` 之后本来就没有这个目录，`git ls-files new_workbench/` 零命中。`doctor` 的 `paths` 行里出现 `…\new_workbench\config\agent.json` 是**默认配置路径**，文件不存在属正常；看到这个路径说明某项功能要靠它，不是装错了。

**`doctor` 的退出码按 `result` 算。** `result: ok` 与 `result: warn` 都是 rc=0，只有 `result: fail` 是 rc=1。`warn` 不代表不能用（例如还有未收尾的派单），它是「有事值得看」。脚本里判失败请用退出码，不要 grep 文本里的 `[WARN]`。

依赖之外还有一段可以本地跑的回归：`python -m unittest discover -s tests -v`（持续增加，每条反例都在里面）。

## 想懂思想，不想读代码

七篇短文，每篇论证一个设计决定。只有十分钟就读 01 和 07。

| # | 篇目 | 一句话 |
|---|---|---|
| [01](docs/design-philosophy/01-core-architecture.zh.md) | **核心架构** | 角色、记忆外包、事件、分阶段交付 —— 整个形状。 |
| [02](docs/design-philosophy/02-requirements-analyst.zh.md) | **需求分析员** | 模糊需求来得太早。预审先把它变成可判定的。 |
| [03](docs/design-philosophy/03-agent-communication.zh.md) | **Agent 间通信** | 短指令加引用胜过长解释，因为长解释每轮都被重读。 |
| [04](docs/design-philosophy/04-human-reporter.zh.md) | **面向人的 Reporter** | 状态视图应当只读、对未知诚实、只回答一个问题。 |
| [05](docs/design-philosophy/05-artifact-recycle-bin.zh.md) | **产物回收站** | 干活时可用、收尾后可回收、全程可追溯。 |
| [06](docs/design-philosophy/06-token-economics.zh.md) | **Token 经济学** | 贵的 token 是重复的那一份。四种开销，各自可消。 |
| [07](docs/design-philosophy/07-perpetual-context.zh.md) | **永续上下文** | 追更大的窗口是错的方向。蚂蚁早解决过。 |

每篇都有中英两份。[索引](docs/design-philosophy/README.md)。

## 给工程师：真正重要的那一页

```text
super_agent/
  cli.py               once · run · doctor · status · brief · replay · reporter
  engine.py            状态机：按固定规则分类，最多派发一个动作
  assignments.py       Thread × Assignment 生命周期（queued → working → waiting_review → …）
  store.py             index / events / outbox / health —— 除记录外全部可重建
  github_source.py     只读采集 Issue 评论
  dispatch_adapter.py  建、绑、归档 —— 与会话打交道的那层薄壳
  brief.py · ctx_gate.py · reporter.py    恢复包 · 上下文闸 · 状态页
tests/                 持续增加，标准库 unittest，每条反例都写成测试
config/                白名单：允许碰哪个项目、哪张单、哪个动作
```

读代码前值得知道的三件事：

- **只依赖一个包。** `aiohttp`（写在 `pyproject.toml` 里），只给 GitHub HTTP 客户端用；其余模块都用标准库。
- **observe 是默认值。** `--mode observe` 不执行任何外部动作，计数器被断言恒为 0。你不明确放行，它什么都不会做。
- **两张白名单，两个不同的问题。** 一张说「这个引擎能碰哪些单」，另一张说「它能做哪些动作」。分开检查，按这个顺序。

设计与实际完成度：[docs/STATUS.md](docs/STATUS.md)。约定与隐私门禁：[AGENTS.md](AGENTS.md)。

## 关于数字

这个项目只定性描述效果，不承诺百分比。我们唯一用到的数字 —— **大约三次尝试有一次能不改就过** —— 是我们在自己任务构成上的观察，只作为量级参考，不是保证。换模型、换代码库它就会动。我们明确**不能**声称什么，见 [06 · Token 经济学](docs/design-philosophy/06-token-economics.zh.md) §5。

## 许可

MIT，见 [LICENSE](LICENSE)。
