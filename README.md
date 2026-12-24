# super_agent_for_kimi_code

> **给「一个人同时跑好几个 AI 编码项目」的人：一个调度器 ＋ 一层外置记忆。**
> 你需要的不是更大的上下文窗口，而是让不该待在上下文里的东西搬出去。
> [Kimi Code CLI](https://github.com/MoonshotAI/kimi-code) 的周边工具，非官方，与 Moonshot AI 无关。

**文档地图**：`docs/quickstart.md`（最小 allowlist → 网页第一次配置）→ `docs/usage.md`
（日常操作、配置包/完整迁移/备份三种产物）→ `docs/config.md`（全部配置键、来源优先级、
重载与重启语义）→ `docs/STATUS.md`（现状）→ `docs/architecture/`（设计档案）。
多项目机队的部署侧手册由工作台自带（如 `<workbench>/docs/fleet_ops_manual.md`）。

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

### 三步启动

前提只有一步：`python -m pip install -e .`（见上一节）。

**1. 建工作台根，复制启动模板。**

```bash
python -m super_agent.cli init --root D:/my_workbench
mkdir -p D:/my_workbench/scripts
cp scripts/linux/start_launcher.sh D:/my_workbench/scripts/
# Windows (PowerShell): New-Item -ItemType Directory -Force D:\my_workbench\scripts
#                       Copy-Item scripts\windows\start_launcher.ps1 D:\my_workbench\scripts\
```

`init` 不建 `scripts/`（它只建 `config/ data/ state/ handoff/ archive/ backups/ auth/ sessions/ trash/`），所以 `mkdir` 那一行不能省——目录不在时 `cp` 会以 `Not a directory` 失败。复制后模板就在 `<根>/scripts/start_launcher.sh`，第 3 步跑的就是这个路径。

`init` 只打一行：设 `SAFKC_WORKBENCH` 这一个变量即可，`config/agent.json` 与 `allowlist.json` 由根推导（`#P1-1`）：

```text
next: 设这一个变量，再跑 doctor 核对（config/allowlist 由根推导）：
  SAFKC_WORKBENCH=D:\my_workbench
```

**2. 设这一个变量。** 根是唯一必填项：加载器从它推导出 `<根>/config/agent.json`（私有配置）、`<根>/allowlist.json`（白名单）与 `<根>/data`（运行态）。`SAFKC_AGENT_CONFIG`、`SAFKC_ALLOWLIST` 仍可显式覆盖，但不再是启动步骤。

**3. 跑。**

```bash
SAFKC_WORKBENCH=D:/my_workbench bash D:/my_workbench/scripts/start_launcher.sh
# Windows (PowerShell): $env:SAFKC_WORKBENCH='D:\my_workbench'
#                       D:\my_workbench\scripts\start_launcher.ps1
```

跑的是**第 1 步复制到 `<根>/scripts/` 的那一份**，不是仓库里的模板——两者内容相同，但只有前者属于你的部署。默认用**已安装的 wheel**（`pip install -e .` 之后任意 cwd 都能启动）；开发时设 `SAFKC_CHECKOUT=<检出目录>` 才切到源码检出运行。Windows 用 `.ps1`；Git Bash 用 `.sh`（`SAFKC_PYTHON` 可指定解释器，本机无 `python3` 时务必指定）。

没设根时它会直接说「先建根」并 rc=2，不会崩栈。默认 `mode=observe`、`source=none`：只算不写、不读远端，先把环境跑通。

`init` 建的是**两个**配置文件，别混：`config/agent.json` 是私有配置（加载器自动读，只有固定映射表里的键被投影出去，未知键会被严格校验拒绝），`engine.json` 是引擎配置（模板作为 `--config` 传进去）。**页面端口、`readapi`、`bus` 等监听段只能写在 `engine.json`**；写进 `agent.json` 会被按未知键拒绝并报错，不会再有「静默丢弃或顺带生效」的旧行为。

**验证起来了**，另开一个终端：

```bash
python -c "import json,sys; h=json.load(open(sys.argv[1])); print(h.get('running'), h.get('pid'), h.get('last_loop_at'), h.get('code_commit'))" D:/my_workbench/data/health.json
cat D:/my_workbench/data/workbench_ui.url
```

判活看三件套：`running=true` 且 `pid` 存活、`last_loop_at` 心跳新鲜（<300s）、监听端口归同一 pid；`code_commit` 与 `git rev-parse --short HEAD` 一致。`degraded` 只汇总部分腿（例如总线没起时它可能为 `true`），`health.running` 是上一次写入的遗言，都不能单独当存活证明；页面地址以 `workbench_ui.url` 为准，组件健康行（`/health` 或 `data/health.json` 的组件列表）逐腿给出状态与 `last_error`。

**`workbench_ui.url` 不存在＝页面腿没起**，最常见的原因是端口被占（默认 `58733`）。先查：`netstat -ano | grep 58733`。要换端口就写进 `<根>/engine.json`（不是 `agent.json`）：

```json
{"workbench_ui": {"port": 58999}}
```

端口被占或 bind 失败时，组件健康行会记录 `last_error` 并清掉 `workbench_ui.url`，引擎照常跑轮次；换端口或关掉页面腿（`"enabled": "off"`）后重启即可。

### 打开页面完成第一次配置

启动后从 `<根>/data/workbench_ui.url` 打开页面（地址每次启动重新生成；设过常驻密码后先到 `/login` 输入密码，`?t=` 令牌仅供首次设置密码与救急）：

1. **`/config`** 看脱敏配置与四端口表：来源、当前有效值、重启级别、待重启提示。
2. **`/config/write`** 用真实表单 preview → confirm → apply 改配置：项目增改删（仓库、`cwd`、`mode`、`issues`、`actions`、角色、`at_mode`、`rules_root`、`source`、`credential` 指针）、`gh_projects` 项目登记、模型画像与 worker rotation、`engine_update`（`display_tz`、四端口等）、`ctx_gate` 阈值、角色表、配置包/账本/规则导入导出。预览显示逐文件 diff 与 `plan_hash`，确认后才写入；字段/目标 revision 变化会要求重新预览。
3. **`/config/credentials`** 按项目设置或清除 GitHub 凭据（只写不读回，预览只给项目、目标与掩码）。
4. **`/migration`** 做整机迁移：源机导出、干净目标机恢复或同机 clone，详见 `docs/usage.md`。
5. **`/health`** 看每腿健康与端口冲突；**`/projects`**、**`/overview`**、**`/deployment`**、**`/backups`** 等同源只读页回答「现在配成了什么、跑到哪」。

改 `engine.json`/`config/agent.json` 的磁盘直接编辑仍可用；未知键、类型错、越界端口一律拒绝并报字段路径（见 `docs/config.md`）。`allowlist.json` 每轮热重载，其余配置按重启级别生效。

**新手完整主线**：安装/`init` → 启动 → 打开页面 → `bootstrap check` → 页面新增项目并登记 `gh_projects`、凭据、模型 → 预览确认配置 → 配置包导出（`/config/write` 或 `workbench_config_cli`）或源机完整导出（`/migration` 或 `migration export`）→ 可信通道传包 → 目标机恢复（`migration restore` 或 bootstrap 页面 `/migration`）与检查。命令细节见 `docs/usage.md` §6。

想让它真读 GitHub，把 `SAFKC_SOURCE=live` 和 token 交给它；想让它真做事，再填白名单、换 `SAFKC_MODE=assist`。下面的七步是每一步的细看版，踩过的坑都在里面。

### 第一次完整链路前：`bootstrap check` / `run`

`init` + `observe` 不是终点。`bootstrap check` 是只读预检：不改任何文件，逐项报告「这里能不能跑完整链路」（解释器、包、工作台根、agent 配置、旧 UI 键、规则、session root、运行态根、模型画像、凭据、项目、白名单），缺什么给一行 `fix`。

```bash
python -m super_agent.bootstrap check --root D:/my_workbench
```

- `--root <目录>` 只对这一次命令有效（等价于 `$SAFKC_WORKBENCH`），干净环境也能直接解析根；也可传 `--project <键> --cwd <项目目录>` 顺带核项目。
- 退出码：`0` 全过；`1` 有缺项；`2` 没跑成（如配置错误）。`models` 与 `credential` 对新根默认报缺，配好对应画像表 / token 后再跑。

`bootstrap run` 是真实一次性的 PM→WK→QA→SR 全链路编排，要求 `--confirm` 且必填 `--repo <owner/name>`（没有默认仓，写测试 Issue 到你点名的仓）：

```bash
python -m super_agent.bootstrap run --confirm --repo yourname/yourrepo --root D:/my_workbench
```

### 七步细读：每步该看到什么

七步。每步都写了「你应该看到什么」，不符时看括号里指的那一节。第 3 步是新的：2026-11 之后引擎要一个显式的工作台根，不再靠猜。

**1. 克隆并安装。** 先自己看一眼 `python -V`：要求就是 `pyproject.toml` 的 `requires-python`，即 3.10 及以上。

```bash
git clone <this repo> && cd super_agent_for_kimi_code
python -m pip install -e .
```

看到 `Successfully installed … super-agent-0.1.0`（前面还会列它带来的 `aiohttp` 等包）即可。（装不上：多半是 Python 低于 3.10，或 pip 没写进 PATH。）

**2. 先跑一次体检。** 这一步不需要任何凭据。若你的 shell 里设过 `SAFKC_AGENT_CONFIG`（指向某个私有工作台的配置），先 `env -u SAFKC_AGENT_CONFIG` 再跑，否则路径会解析到那个工作台而不是这个 clone。

```bash
python -m super_agent.cli doctor
```

全新机器上会看到 `[FAIL] bus-down`，末行 `result: fail`、退出码 1——**这是正常的**：这台机器还没起事件总线 daemon，而 `doctor` 把「总线连不上」算作 fail，不是 warn。步骤 3 之后的一切都不受影响（见下文「四件容易误会的事」）。其余行应是 `[OK]`。本步还会多打一行 `workbench unresolved (…三选一…)`：那是步骤 3 要解决的事，先在步骤 3 里定根。哪一项不对：看该行右侧的检查名，每行自带一句人话解释；检查表在 `super_agent/engine_parts/doctor.py`。

**3. 定工作台根。** 工作台根是这个部署自己的目录：运行态、私有配置、备份都在它下面。它只由这三处之一决定，优先级从上到下：

1. `--root <目录>` —— 这一次运行显式指定；
2. `$SAFKC_WORKBENCH` —— 这个部署的常设答案；
3. **反推** —— 只有 `<运行态>/events.jsonl` 真实存在、且候选目录带工作台标记（`config/agent.json`／`engine.json`／`allowlist.json`／`data`）时才成立，并且一定打一条 WARN 说明它反推到了哪个目录。

三处都没有就**报错退出**（rc=2，`inspect: 工作台根未解析…`），不回落到当前目录、也不回落到本仓：根下面每条路径都跟着它走，猜错根比明确报错更危险。

```bash
python -m super_agent.cli init --root D:/my_workbench
export SAFKC_WORKBENCH=D:/my_workbench              # Windows: set SAFKC_WORKBENCH=D:/my_workbench
python -m super_agent.cli inspect
```

`init` 打印 `initialized D:\my_workbench  created=12 entries`，逐行列出 `config/`、`data/`、`state/`、`handoff/`、`archive/issues/`、`backups/`、`auth/`、`sessions/`、`trash/` 与 `config/agent.json`、`engine.json`、`allowlist.json`，然后只打印上面那一行 `SAFKC_WORKBENCH=…`。对已有的根再跑会被拒：`init: …已存在：init 不覆盖已有配置（确要重建请加 --force）`，rc=1。

只要设了根，`config/agent.json` 与 `<根>/allowlist.json` 都会被自动推导（`#P1-1`）。`SAFKC_ALLOWLIST` 仍可用于高级覆盖；在 `<根>/config/agent.json` 里写 `"github": {"allowlist_file": "<绝对路径>"}` 也可。`init` 在根下建好的空 `allowlist.json` 会被默认读取。

**`agent.json` 不是 `--config`。** `init` 生成两个文件：`config/agent.json`（私有配置，加载器 `agent_config` 自动读，键按固定映射表投影）与 `engine.json`（引擎配置，作为 `--config` 传入）。页面端口、`workbench_ui`、`readapi`、`bus` 这类监听段只认后者——写进 `agent.json` 会被严格校验器按未知键拒绝并报错；改端口最省事是直接在页面 `/config/write` 做 `engine_update` 或编辑 `<根>/engine.json`。模板里的 `SAFKC_ENGINE` 默认就指向 `<根>/engine.json`。

回收站地址可配（`paths.trash_root`，全局共用、不分项目）：不配置就是 `<root>/trash`，改了地址**不迁移已有内容**，旧目录原地不动。`inspect` 的 `evidence.trash` 报实际路径与来源（`config`／`default`），`doctor` 的 `workbench` 行打 `trash=… trash_source=…`。

`inspect` 首行应是 `workbench  root=D:\my_workbench source=env`，随后两行给 `config`（是否存在、revision、schema）和 `dirs`（`present=8/8`），最后一行是 token 的**来源**（不打印值）。**`source=env` 就是这一步的判据**：

- 看到 `source=inferred` —— 环境变量没生效，按它自己打的那条 `WARN 工作台根是反推得到的（…）；建议显式设 $SAFKC_WORKBENCH` 处理；
- 看到 `source=argument` —— 你传了 `--root`，只对这一次有效，别指望下一条命令还记得；
- rc=2 且 `inspect: 工作台根未解析…` —— 三处都没给，按提示三选一。

设了 `SAFKC_WORKBENCH` 之后，`doctor` 的 `paths` 行里 `config=` 与 `allowlist=` 都指向 `<根>` 下（`config/agent.json`、`allowlist.json`），不再指向源码树的 `new_workbench/`。若 shell 里全局设过 `SAFKC_AGENT_CONFIG`，它优先于 `SAFKC_WORKBENCH`——想用新根就先 `env -u SAFKC_AGENT_CONFIG` 再跑。

**4. 告诉它盯哪个仓库。** `config/allowlist.json` 出厂是空的 `{"projects": {}}`，这不是装错了，是**故意留给你填**：它决定引擎能碰哪个项目、哪张单、哪个动作。

出厂空表是一份**合法**配置，含义是「允许零个项目」，不是坏文件：`doctor` 里 `config` 那一行仍是 `[OK] ok … allowlist ok projects=[]`，`once` 也照常 `rc=0`——它读得动，只是一个动作都不会被批准。（整体 `result` 是不是 ok 还取决于别的行，比如没起总线时是 fail，见步骤 2。）所以「装坏了」和「空表」外观不同：坏文件明确报 `config-bad`（见下），空表不报错，只是什么都不允许。**判断依据是 `projects=[]` 这五个字，不是有没有报错。**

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

`config` 行应变成 `allowlist ok projects=['my-project']`。填错（缺 `schema_version`、`repo` 不是 `owner/name`）会看到 `[FAIL] config-bad: allowlist …` 并以 rc=1 结束，不会静默跳过。之后 `once`／`run` 怎么办取决于有没有上一份好副本（`<state_dir>/allowlist.last-good`）：有就继续用那一份并打一条 WARN，没有就 `config refused: …`、rc=2，一轮都不跑。两种结果与原文见 [docs/quickstart.md](docs/quickstart.md)。字段含义见 [docs/config.md](docs/config.md) §5 与 `config/sample.allowlist.json`。

上面那份是全量写法。新人不该第一次就抄全量：加载器只强制 `schema_version`、`projects`、每个项目的 `repo` 与 `cwd`，其余都有默认值。最小可跑的一份在 [docs/quickstart.md](docs/quickstart.md)；也可以直接在页面 `/config/write` 新增项目。本地覆盖写 `<根>/allowlist.local.json`（只允许覆盖 `repo`/`issues`/`actions`/`mode`/`roles`/`at_mode`），项目名与仓库登记写到 `<根>/config/gh_projects.json`，GitHub 凭据写到 `/config/credentials`（落 `<根>/auth/projects/<项目>.env`）。

读的是哪一份也要看清：`doctor` 的 `paths` 行会打 `allowlist=<路径>`。设了 `SAFKC_WORKBENCH` 时它默认指向 `<根>/allowlist.json`（`init` 已在根下建好这份空文件）。也可以在 `<根>/config/agent.json` 里加 `"github": {"allowlist_file": "<绝对路径>"}`——相对路径按进程当前目录解释，会把指向悄悄落到别处（实测：写 `"allowlist.json"` 得到 `config-bad: cannot read allowlist allowlist.json; nothing is allowed`）。

**5. 给它一个真数据源。** 默认 `source=none`，什么都不读。读 GitHub 需要 token 和一份最小引擎配置：

```bash
export GITHUB_TOKEN=<你的只读 token>
cat > safkc.json <<'EOF'
{"github": {"source": "live", "repo": "yourname/yourrepo"}}
EOF
```

token 需要什么 scope 见 [docs/auth.md](docs/auth.md) 与 `docs/config.md` §8；优先在页面 `/config/credentials` 按项目写入（只写不读回），或使用 `auth/github.env`；不要写进任何被跟踪的文件。

**6. 跑一轮，看它读到了什么。**

```bash
python -m super_agent.cli once --mode observe --source live --config safkc.json
```

看到一行 `mode=observe issues=N new_comments=M processed=M needs_person=… external_actions=0`：`issues` 是读到的单数，`new_comments` 是本轮读到的评论数（第一轮会把历史全算一遍），`external_actions=0` 是设计——observe 一个外部动作都不做。

缺 `github.repo` 会以 rc=1 结束并打 `warning: issues: SourceError: github.repo must be 'owner/name' for source=live`，不会假装跑过了。

**7. 让它持续跑，只看「什么需要人」。**

```bash
python -m super_agent.launcher --mode observe --source live --config safkc.json run
python -m super_agent.cli reporter --out status.html      # 另开一个终端
```

`status.html` 是自包含页面，浏览器打开即可。想让它真做事，把 `--mode observe` 换成 `assist`，并在 allowlist 里放行动作——在那之前它只计算。

**`launcher run` 不打逐轮行**。`round=N ok=observe …` 是 `cli run` 的输出，走的是 `super_agent/runloop.py` 的打点；`launcher` 走 `runner.Runner`，那三条路上没有任何 `print`。它跑起来后标准输出只有这几类：`WARN allowlist …`、`上游解析：…`、`[DELIVERY] …`、`[DECIDE] …`；正常收到停止信号时，最后补一行 `launcher stopped: phase=… stalled=…`（`launcher.py` 在 `finally` 之后打；用 `timeout`／任务管理器直接杀进程不会走到那里）。想知道它在不在跑、跑了几轮，看下面这两处，别指望 stdout：

```bash
grep -c '"type": "run.started"' D:/my_workbench/data/events.jsonl   # 累计跑了几轮
python -m super_agent.launcher status                               # last_loop_at = 最近一轮完成时间
```

`status` 打的是锁与健康快照（`last_loop_at`、`phase`、`code_commit`），`--state-dir` 是**全局选项**，要写在 `status` 前面：`python -m super_agent.launcher --state-dir <state_dir> status`（写在后面会被 argparse 拒掉）。readapi 的 `/healthz`（默认 `58732`）与工作台的 `/health`（默认 `58733`）共用健康投影；`health.running` 不能单独证明存活。

用 `launcher run` 而不是 `cli run` 的区别只有一处，但正是这一步要的：**launcher 把本地页面当作一条腿一起起**。地址不在标准输出里，而写在 `<state_dir>/workbench_ui.url`：

```bash
cat D:/my_workbench/data/workbench_ui.url
# http://127.0.0.1:58733/?t=<token>
```

- 端口默认 `58733`；要改就在 `<根>/engine.json` 里写 `{"workbench_ui": {"port": 58734}}`（或页面 `/config/write` 的 `engine_update`）——`workbench_ui` 只认引擎配置，写进 `agent.json` 会被未知键校验拒绝；
- 同理关页面：`engine.json` 里写 `{"workbench_ui": {"enabled": "off"}}`（字符串 `off`／`none`／`0`／`false` 或布尔 `false` 等价）；
- **token 每次启动重新生成**，所以地址永远从这个文件读，不要硬编码、也不要存进任何被跟踪的文件；
- **常驻登录密码**（#176）：打开 `/login`，在「设置登录密码」里设一个（需带 `?t=` 令牌，防止先到者抢设）。之后：
   - 未登录访问任何页面 ⇒ 登录页；密码对 ⇒ 种一个 30 天的签名 Cookie，**引擎重启不影响它**；
   - 设了密码后 `?t=` 令牌**不再放行**，所以别把地址文件当长期凭据；
   - 连续错 5 次锁 15 分钟（`config/workbench_ui.json` 的 `max_failures`／`lockout_minutes` 可改），锁定期返回 429 带 `Retry-After`；
   - 密码**只存哈希**（PBKDF2-HMAC-SHA256，60 万轮），明文不落盘、不进日志与事件流。该文件含哈希，建议限本机可读：`chmod 600 config/workbench_ui.json`（Windows 无 POSIX 权限位，继承目录 ACL）；
   - 忘记密码：删掉该文件里的 `workbench_ui.password_hash` 后重启页面，用启动时打印的 `?t=` 进入重设；
   - 登出用 `POST /logout`（清 Cookie），不用 GET——一键登出链接会被预取清掉会话；
   - 会话是**无状态签名**：登出只让浏览器不再发送它，浏览器外留存的旧值一直有效到过期或改密码；
- `<state_dir>/workbench_ui.url` **不存在＝页面腿没起**。最常见的原因是端口被占或 bind 失败：先 `netstat -ano | grep 58733` 看有没有别的进程听着；组件健康行会写 `last_error`，页面 `/health` 与 `/config/write` 的端口表也会标冲突（配置内重复 `config_duplicate` 或被占 `port_in_use`）。换端口或关页面后重启；引擎本身不受影响，照常跑轮次。

实测过一遍：`{"workbench_ui": {"port": 58734}}` 起完后 `workbench_ui.url` 就是 `http://127.0.0.1:58734/?t=…`，`curl` 该地址得 `http=200`，页面标题是「现在什么需要我」。

打开首页（`/`）应看到「需要我」：读取与跳转都是 GET。导航覆盖 `/overview`（总体概览）、`/deployment`（部署）、`/projects`（项目）、`/questions`（AT 问卷）、`/config`（配置，脱敏）、`/config/write`（配置写操作）、`/config/credentials`（项目凭据）、`/migration`（迁移任务）、`/backups`（备份/归档）、`/health`（健康）、`/timeline`（时间线）、`/backlog`（积压）、`/search`（搜索）、`/events`（事件流）、`/audit`（操作审计）。只读页与 `inspect` 同源；写页面走 preview → confirm → apply，真实表单无 JavaScript 也能完成。

白名单拒绝**不在标准输出里**。它写进 `<state_dir>/events.jsonl` 的一行（没定根时是本仓的 `data/events.jsonl`）：

```json
{"type": "dispatch.refused", "reason": "no project claims this repository (repository not allowlisted)", "issue": <单号>}
```

`once` 与 `cli run` 只打它们那一行 summary：看到 `external_actions=0` 且 `rc=0` 时，标准输出**告诉不了你**是「本来就没活干」还是「有活但被白名单拒了」。`launcher run` 连那行 summary 都不打，所以对它来说标准输出更说明不了问题。

想知道就看事件流——这是目前唯一的出口（让它出现在 stdout 已登记为 #81 的范围）：

```bash
grep '"type": "dispatch.refused"' D:/my_workbench/data/events.jsonl
grep '"type": "run.completed"'  D:/my_workbench/data/events.jsonl | tail -1
```

第一行是每一条拒绝及其 `reason`（只有真的产生了待派动作、又在白名单这一步被拒时才有——`engine.py:2617` 那段；纯 observe 且零项目时它不出现）；第二行是最近一轮的 summary（`processed`、`needs_person`、`external_actions`）——正是 `cli run` 打在屏幕上那组数的出处，只是换到这里。

顺带一句免得你白试：想在 allowlist 里故意写个错单号来验证拒绝，是验不出来的。`issues` 每轮会被改写成数据源返回的真实单号（`engine.py` 的 `_sync_allowlist_issues`），写错的单号很快就不存在了。真正长期有效、可复现的拒绝是**项目名与仓库对不上**，也就是上面那条 `no project claims this repository`。

### 四件容易误会的事

**`bus` 是可选的。** 它是 WSS 事件总线（`super_agent.wss_bus`），用来自动唤醒会话。没有它 `observe` 模式照常工作：实测总线端口关掉时，`once` 与 `run --mode observe` 都照常 `rc=0` 跑完每一轮，只有 `doctor` 的 `bus` 项会报 `[FAIL] bus-down … unreachable: timed out`。这一项 FAIL 不影响前五分钟体验；需要自动唤醒时再起 daemon：`python -m super_agent.wss_bus --daemon`（`--status` 看状态，`--install-autostart` 开机自启）。

**`new_workbench/` 是可选的。** 它是本仓自己的默认工作台目录（放运行态、会话台账、私有配置）。safkc 没有它也能跑——`git clone` 之后本来就没有这个目录，`git ls-files new_workbench/` 零命中。`doctor` 的 `paths` 行里出现 `…\new_workbench\config\agent.json` 是**默认配置路径**，文件不存在属正常；看到这个路径说明根没指向你自己的目录（没设 `SAFKC_WORKBENCH` 或 `SAFKC_AGENT_CONFIG` 指向了别处），按步骤 3 定根就不会再看到它。

**工作台根只有一处定义，但它和 `new_workbench/` 不是一回事。** 根是步骤 3 定的那个目录（`--root` → `$SAFKC_WORKBENCH` → 证据反推），`new_workbench/` 只是没有根时的历史默认位置。两者都不存在时引擎照常跑一轮（`once --source none` 实测 `rc=0`），只是运行态落在当前检出里、`doctor` 的 workbench 行打 `workbench unresolved (…)`。**不设根不会让运行态散落到各个当前目录**——反推要求实打实的 `events.jsonl` 证据，证据不足就明确报错，不猜。

**`doctor` 的退出码按 `result` 算。** `result: ok` 与 `result: warn` 都是 rc=0，只有 `result: fail` 是 rc=1。`warn` 不代表不能用（例如还有未收尾的派单），它是「有事值得看」。脚本里判失败请用退出码，不要 grep 文本里的 `[WARN]`。

依赖之外还有一段可以本地跑的回归：`python -m pytest tests/ -q`（持续增加，每条反例都在里面；无 `-n` 时串行，CI 用 `-n 8`）。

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
  engine_parts/archive.py  归档一个会话 —— 唯一后端 direct，回读确认才算成功
  brief.py · ctx_gate.py · reporter.py    恢复包 · 上下文闸 · 状态页
tests/                 持续增加，pytest 用例，每条反例都写成测试
config/                白名单：允许碰哪个项目、哪张单、哪个动作
```

读代码前值得知道的三件事：

- **只依赖一个包。** `aiohttp`（写在 `pyproject.toml` 里），只给 GitHub HTTP 客户端用；其余模块都用标准库。
- **observe 是默认值。** `--mode observe` 不执行任何外部动作，计数器被断言恒为 0。你不明确放行，它什么都不会做。
- **两张白名单，两个不同的问题。** 一张说「这个引擎能碰哪些单」，另一张说「它能做哪些动作」。分开检查，按这个顺序。

设计与实际完成度：[docs/STATUS.md](docs/STATUS.md)。约定与隐私门禁：[AGENTS.md](AGENTS.md)。
上下文闸的六条线及其配置写法：[docs/ctx_gate.md](docs/ctx_gate.md)。

## 关于数字

这个项目只定性描述效果，不承诺百分比。我们唯一用到的数字 —— **大约三次尝试有一次能不改就过** —— 是我们在自己任务构成上的观察，只作为量级参考，不是保证。换模型、换代码库它就会动。我们明确**不能**声称什么，见 [06 · Token 经济学](docs/design-philosophy/06-token-economics.zh.md) §5。

## 许可

MIT，见 [LICENSE](LICENSE)。
