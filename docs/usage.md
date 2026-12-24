# 使用说明（完整版）

> 第一次装：先看 `README.md` 的「三步启动」（`init` → 设 `SAFKC_WORKBENCH` → `start_launcher`）
> 与 `bootstrap check/run`；本文件是日常操作全量参考；
> 配置键含义见 `docs/config.md`；多项目机队的工作台侧手册（含 daemon 薄壳与一键脚本）
> 由部署自带（如 `<workbench>/docs/fleet_ops_manual.md`）。路径一律用占位符：
> `<engine>`＝本检出，`<wb>`＝工作台根，`<state>`＝运行态根。

## 1. 两种跑法

| | 单仓 launcher | fleet 机队 |
|---|---|---|
| 形态 | `python -m super_agent.launcher run` 一进程全腿 | daemon(总线)＋`fleet_cli serve`(控制器)＋每项目一个 headless 子进程 |
| 项目数 | 1（`github.repo`） | N（`fleet_specs.json`） |
| 谁绑端口 | 本进程（bus/readapi/workbench_ui/AT） | 只有 daemon 绑 58800；子进程零绑定 |
| 适用 | 单项目部署/开发 | 多项目生产（项目×凭据×规则隔离） |

单仓入口（引擎自带）：`run` 常驻、`once` 跑一轮、`status`/`doctor` 只读。
机队入口（工作台脚本）：拉起 daemon 薄壳→`fleet_cli serve`；控制器 adopt/renew，
子进程租约过期宽限 3×TTL 自停。`health.json` 的 `running` 是遗言，判活只看
pid 在＋心跳新鲜＋端口归同 pid。

## 2. 命令面

### launcher（进程本体）
```bash
python -m super_agent.launcher --config <engine.json> --state-dir <state> \
    --allowlist <allowlist.json> run          # 常驻；--mode assist --source live 常配
python -m super_agent.launcher ... status      # 锁与健康快照（--state-dir 在子命令前）
python -m super_agent.launcher ... stop        # 安全停：外部启动的进程如实返回 sent:false
```
全局选项（`--config/--state-dir/--allowlist/--mode/...`）必须写在子命令**前**。

### cli（引擎面）
`once run status doctor init inspect backup backup-verify migration-preview migration-apply
archive-scan archive-apply archive-prune backup-prune export restore unblock closeout
resolve replay resume-read resume-index reconcile brief context reporter recycle`
常用：
```bash
python -m super_agent.cli inspect                      # 工作台根解析报告（只读）
python -m super_agent.cli doctor                       # bus/source/cursor/assignments 体检
python -m super_agent.cli resume-read --issue <n> --by <谁> [--max-pages N]   # 解除读挂起
python -m super_agent.cli recycle archive <sid>        # 关单归档 bound 会话
```

### fleet_cli（机队控制器）
```bash
python -m super_agent.fleet_cli --specs <fleet_specs.json> --control-root <fleet根> \
    [--base <engine.json>] <verb>
# verb: status [--table] | start [--project k] | stop [--wait-s s] | restart |
#       export | serve | install-autostart | remove-autostart
```
退出码：0 成／2 输入／3 他控制器占用／4 有项目拒／5 起不动。`serve` 常驻：锁、
adopt/start、每 30s 续租；**只续租不重启**——拉起用 `start`。

### wss_bus（控制面总线，daemon）
```bash
python -m super_agent.wss_bus --daemon          # 引擎自带入口（--status 判活）
python <wb>/tools/wss_bus_safkc.py --daemon     # 工作台自带的薄壳（部署才有，safkc 仓里没有）
python -m super_agent.wss_bus --self-test       # 离线自检（无网络）
python -m super_agent.wss_bus --probe           # 端到端：建 wk-probe 会话→发帧→回收
```

### issue_cli（Issue 通道，唯一入口）
```bash
python -m super_agent.issue_cli <verb> --issue <n> [--project <key>] [--env-file <cred>]
# verb: show | comments | create | open | hold | close | comment | edit | label |
#       flow | bind | projects | labels-init | list | verify
```
政策：create/open/hold/close/edit/label/flow 归 supervisor；comment 全员（自动加角色
前缀）；**写操作落 ledger**；单号只解释本仓，跨仓写全 `owner/repo#N`。

### console（会话控制）
`list status abort send approvals pending tasks cancel-task stop steer messages`
（管控 Kimi Code 服务端会话；KIMI_CODE_HOME 定位服务端。）

### 其余工具
```bash
python -m super_agent.ctx_gate --self-test                 # 判定矩阵自检
python -m super_agent.ctx_gate --name <会话键>             # 派单闸（rc 4/5/6=拒）
python -m super_agent.at --help                            # AT 需求包操作（start/serve/questions/open）
python -m super_agent.project_process --runtime-root <r> \
    --spec <manifest.json> --print-config                  # 子配置预览（不起进程）
```
章程四层解析是库能力（`charters.charter_layers(name, cwd, spec=...)`），
工作台侧的接线自检见部署自带的 `charter_wiring_check.py`。

### 配置、迁移与预检入口

```bash
python -m super_agent.bootstrap check --root <root> [--project <key> --cwd <dir>] [--json]
python -m super_agent.bootstrap run --confirm --repo <owner/name> --root <root>
python -m super_agent.workbench_config_cli export --root <root> --out <package.json>
python -m super_agent.workbench_config_cli preview --root <root> --package <package.json> [--remap KIND=PATH ...]
python -m super_agent.workbench_config_cli apply --root <root> --package <package.json> --plan-hash <hash> --confirm
python -m super_agent.migration export --root <source> --out <dir> [--include-auth] [--json]
python -m super_agent.migration restore --package <pkg> --target <root> --dry-run
python -m super_agent.migration restore --package <pkg> --target <root> --yes [--remap KEY.DIR=NEW ...] [--json]
python -m super_agent.migration status --root <controller> --job <id> [--runtime-root <dir>] [--json]
python -m super_agent.migration_worker --root <controller> --job <id> [--runtime-root <dir>]
python -m super_agent.workbench_ui_legacy preview --root <root>
python -m super_agent.workbench_ui_legacy apply --root <root> --confirm
python -m super_agent.workbench_config_display --root <root> --set display_tz=UTC --confirm
```

三种产物的用途、格式与流程见 §6；配置键见 `docs/config.md`。

## 3. 一条 issue 的完整生命周期

1. **建单**：`issue_cli create`（默认挂 `stage:on-hold`）→ `flow` 选 `at/standard`。
2. **开工**：`open` 摘挂起。引擎（assist）每轮：列单→增量读评论→状态机
   （Thread×Assignment）→确定性快通道（QA 直通/释放/对账四条件两轮）。
3. **AT 分支**：AT 问卷 comments 标 `verdict: questions/ready` → supervisor 按精确
   hash 批准（`at_cli`）→ PM 按 packet 路由派工；需求变更=新 revision，旧 Assignment 停。
4. **人工协作**：worker/QA 是会话（console 派发，章程四层预热：contract→基线→
   工作仓→项目层）；评论强制角色前缀；裁决归属看正文末行 `<!-- session: 键名 -->`。
5. **关单**：引擎只核对四条件两轮，**不代关**；`issue_cli close` 须先有 `[QA]` 评论。

读挂起（#127/#128）：翻页超预算即 `read_paused`，每轮零请求；唯一解除
`cli resume-read`（同时 dismiss 事件）。

## 4. 判活与排障

- **三件套**：pid 在 ＋ `last_loop_at` 新鲜（<300s）＋ 端口监听归同 pid。
- `cli doctor`：bus/source/cursor/assignments 分项；degraded 子进程先看
  `fleet_child.log`（DECIDE 腿）与 `health.json.last_error`。
- 常见 degraded：`bus unreachable`（daemon 没起/挂了，起 daemon 即自愈）；
  GitHub 404 on `/repos/X/issues`（私有仓匿名读——`GITHUB_TOKEN` 没注入）；
  `PageFetchFailed`（网络/代理）。
- 列单为空先核两件事：`github.source` 是不是 `live`；open issue 是否全带
  `on_hold_labels`（全挂起=正确空集，不是故障）。
- 机队异常：控制器活着但子进程 dead＝by design（serve 只续租）；`fleet stop`
  在 Windows 对 detached 子进程可能 SystemError，按命令行 taskkill 后代租约已撤销。

## 5. 质量门（合并判据）

```bash
python -m pytest tests/ -q            # 全绿（CI：双平台 × -n 8）
python tools/privacy_gate.py          # rc=0（--refs all 扫全历史）
```
模块尺寸两条表只降不升（`tools/size_baseline.py`）；架构图时效
（`tools/architecture_map.py` 生成，p4_6 测试钉住）；提交作者 safkc-bot
（privacy_gate 扫作者与 origin 私账号）。

## 6. 改配置、配置包、完整迁移与备份

先认准三种产物，**格式与入口不通用**：

| 产物 | 形态 | 包含 | 入口 | 用途 |
|---|---|---|---|---|
| 配置包（schema v3） | 单个 JSON（`package_kind=config`） | agent/engine/allowlist+overlay/gh_projects/模型/角色/workbench_ui/规则/凭据（敏感） | `workbench_config_cli`、页面 `/config/write` 导出导入 | 只搬配置；不含运行态 |
| 完整迁移包 | 目录包（manifest＋control＋运行态等） | 运行态数据、规则、外部成员、可选凭据 | `migration export/restore`、页面 `/migration` | 整机/同机 clone 迁移 |
| 备份包 | 目录包（可校验哈希） | 工作台快照（`--backup-mode` 可控） | `cli backup` / `backup-verify`、`cli migration-preview` / `migration-apply` | 本地回滚/普通备份 |

**不能混用**：配置包 JSON 不能交给 `migration restore`；`cli backup` 的备份包不是完整
迁移包；`cli export/restore`（旧 #81 工作台备份迁移）也不是 `python -m super_agent.migration`
完整迁移。

### 6.1 改配置的入口

- 页面：`/config` 只读脱敏视图；`/config/write` 全部写操作（表单 preview → confirm →
  apply，带 `csrf`/`plan_token`/`plan_hash`，字段或目标 revision 变化需要重新预览）；
  `/config/credentials` 项目凭据（只写不读回）。
- 磁盘：直接编辑 `engine.json` / `config/agent.json` / `allowlist.json` /
  `allowlist.local.json` / `config/gh_projects.json` / 模型画像表 / 角色表 /
  `config/workbench_ui.json`。合法键见 `docs/config.md`；未知键、类型错、越界端口一律
  拒绝并带点路径报错。
- 生效：`allowlist` 每轮热重载；`engine.json` / `config/agent.json` 修改后重启；
  模型/角色/`gh_projects`/`workbench_ui` 按各自读取路径生效。页面写操作标明立即生效／
  需重启／下次调度生效／只读。
- 核对：`python -m super_agent.cli inspect --root <root>` 看解析与来源；
  `python -m super_agent.cli doctor` 看运行面；`python -m super_agent.bootstrap check
  --root <root>` 做完整链路只读预检。
- 旧键迁移：`workbench_ui` 三键（N-05）用 `workbench_ui_legacy preview/apply` 或网页
  `legacy_ui_keys_migrate`；agent `display_tz` 用 `workbench_config_display --set
  display_tz=<zone> --confirm` 或网页 `display_tz_update`（`docs/config.md` §11）。

### 6.2 配置包（`workbench_config_cli`，schema v3 JSON）

```bash
# 源机导出（普通包剥离 auth/ 与密码哈希；敏感包加 --include-sensitive）
python -m super_agent.workbench_config_cli export --root <root> --out <package.json>
# 目标机预览（零写入；外部成员必须 --remap KIND=PATH，也收 OLD=NEW）
python -m super_agent.workbench_config_cli preview --root <root> --package <package.json> \
  [--engine <实际 engine.json>] [--remap <kind>=<path> ...] [--deletions <点路径> ...]
# 用预览打印的 plan_hash 应用（缺 --confirm 非零退出；任何漂移 plan_hash_mismatch）
python -m super_agent.workbench_config_cli apply --root <root> --package <package.json> \
  --plan-hash <plan_hash> --confirm [--engine <实际 engine.json>] [--remap ...]
```

- 普通包不含 `auth/` 与 `workbench_ui.password_hash`（UI 其他字段保留）；敏感包顶部带
  敏感横幅，apply 需 `--include-sensitive`，覆盖已有哈希需
  `--confirm-sensitive-overwrite`，凭据指针变更需 `--confirm-credential-change`。
- 旧 v2 包只能预览，apply 需 `--allow-legacy-v2`；未知版本 `unsupported_package_version`。
- 预算：整包 4 MiB、单成员 512 KiB、成员 500、单层规则 200、单规则 512 KiB。
- 包内 `readme` 列出真实命令、敏感说明与恢复后检查；完整字段见 `docs/config.md` §12。
- 网页同一能力走 `/config/write` 的 `config_import`/−导出操作；上传走
  `/config/import/upload`（multipart，`kind=config|ledger|rules`），导出下载走
  `POST /config/export/<config_export|ledger_export>`（固定附件名）。

### 6.3 完整迁移（`python -m super_agent.migration` 与页面 `/migration`）

**同机/跨机共用两阶段**：源机导出 → 可信通道复制包 → 目标机恢复。方案不内置网络
传输；包目录由用户通过可信通道复制到目标机允许的 `<bootstrap>/incoming/<name>` 或
`<root>/backups/<name>`。

1. **源机导出**
   - CLI：`python -m super_agent.migration export --root <source> --out <dir> [--include-auth] [--json]`
     （`--mode` 只收 `full`；默认剥离 UI 密码哈希与 auth，`--include-auth` 才含明文
     base64 auth 与密码哈希）。`--out` 是输出目录，实际包目录在其下生成
     `<root名>-deploy-<时间>-<id>`，路径见 stdout/JSON 的 `evidence.package`。
   - 网页：`/migration` 选「源机导出」预览并确认；后台 worker 先
     `launcher_stop.stop()` 停源引擎（或源未运行），导出 full 包并校验 manifest。
   - 包位于 controller 运行态根 `migration-jobs/<job_id>/package`；状态文件给出
     `package_ref`/`package_hash`。源引擎停止后源页面不可访问，用
     `python -m super_agent.migration status --root <source> --job <job_id> [--json]`
     读源 controller 权威状态（`migration-jobs/<job_id>/status.json` 与 `events.jsonl`）。
2. **跨机传输**：用户自行把整个包目录复制到目标机允许的 incoming/backups 路径。
3. **完全干净目标机（CLI，推荐）**：不要先 `init` 目标根。

   ```bash
   python -m super_agent.migration restore --package <包目录> --target <空或新根> --dry-run
   python -m super_agent.migration restore --package <包目录> --target <同一新根> --yes [--remap ...]
   ```

   dry-run 展示 `conflicts`/`unresolved`/`rewritten_files` 且不创建目标根；restore 成功
   输出 `start_spec`（`argv`/`env`/`display_command`），按它启动后检查 `health.json`、
   `code_commit`、有效 engine 配置、`workbench_ui.url` 与页面可访问性。
4. **使用网页的干净目标机**：先 `init` 并启动一个独立 **bootstrap** 工作台根，打开
   `/migration`，选 incoming 包、空/不存在 target 与 remap 预览，确认后 worker 后台恢复
   并启动 target；完成回执写 target 运行态根的只读 `migration-receipt.json`（最终状态、
   job_id、包哈希、脱敏后的目标页面地址、postcheck），页面地址去掉 `?t=` 令牌。target
   只读取该完成副本，不写 job 状态。不要把 target 根先 `init`（先 `init` 产生的同名
   冲突会逐个列出并拒绝整单）。
5. **同机新根/clone**：`/migration` 的 clone（controller_root = source），target 必须
   为空或不存在；源停止、export、restore、启动 target 在同一 job 完成，支持
   `cwd`/`rules_root`/`source.options` 与 allowlist/overlay/gh/模型/角色 remap，以及端口
   dotted remap（如 `workbench_ui.port=59001`、`readapi.port=...`、`bus.port=...`、
   `engine.at_question_port=...`）。源根不删除；成功后源保持停止，失败回滚时尽量重启源
   并报告 `manual_needed=true`。

**外部成员与 remap**：根外 allowlist/overlay/`gh_projects`/模型画像/角色表作为
`control/external/<kind>.json` 成员，用 `--remap allowlist=<path>`、`overlay=`、
`gh_projects=`、`model_profiles=`、`roles=` 指定落点并同步改写 `config/agent.json`
（及 engine 中存在时的声明）。路径改写覆盖 allowlist 项目的 `cwd`、`rules_root`、
provider 注册表中声明为路径的 `source.options`；`credential`/`credential_ref` 不按路径
猜测，旧路径→新路径与 `alpha.cwd=` 形式都接受。

**任务状态、锁与 worker**：

- 独立后台 worker：`python -m super_agent.migration_worker --root <controller> --job <id>
  [--runtime-root <dir>]`（网页 confirm 后自动 detached 启动）。
- 状态机：`previewed → confirmed → stopping → exporting/restoring → starting →
  completed/failed`；唯一权威文件在 controller 解析运行态根（优先 `--state-dir`，否则
  有效 `state_dir`，不硬编码 `data/`）下 `migration-jobs/<job_id>/status.json` 与
  `events.jsonl`。
- 锁：job 锁、controller 单任务锁、source 维护锁、target 父目录路径锁
  `.safkc-target-<hash>.lock`（不为放锁创建 target 根）与 target 运行态维护锁；获锁后
  重算 plan 与 revisions，不一致 `plan_stale`。
- 停止只调 `launcher_stop.stop()`；启动只调 `start_spec()`，`argv` 固定为
  `<sys.executable> -m super_agent.launcher --config <恢复后 engine> --state-dir
  <恢复后运行态根> --allowlist <恢复后 allowlist> run`，`env` 设
  `SAFKC_WORKBENCH`/`SAFKC_AGENT_CONFIG`/`SAFKC_ALLOWLIST`（有角色表时附
  `SAFKC_ROLES_FILE`），先移除继承的 `agent_config_keys.ENV` 路径覆盖；凭据环境变量值
  与 token/密码哈希不写入 display/日志/任务状态。
- 普通完整迁移包剥离 `workbench_ui.password_hash`（保留其他 UI 字段）；敏感才带哈希与
  auth base64。

### 6.4 备份与旧备份迁移

```bash
python -m super_agent.cli backup --root <root> [--out <dir>] \
  [--backup-mode {auto,full,config_only}] [--json]     # 快照工作台为可校验目录包
python -m super_agent.cli backup-verify --package <包目录> [--json]  # 结构、哈希、schema
python -m super_agent.cli backup-prune --root <root> [--package <包名> ... --confirm] [--json]
python -m super_agent.cli migration-preview --package <备份包> --target <root> \
  [--remap OLD=NEW ...] [--plan-out <plan.json>] [--json]   # 旧 #81 备份导入预览
python -m super_agent.cli migration-apply --plan <plan.json> [--json]  # 应用预览计划（回滚保护）
```

`backup --backup-mode`：`auto` 在引擎存活时回退 `config_only`；`full` 在引擎存活时拒绝；
`config_only` 只备份配置。备份包与 §6.3 的完整迁移包结构不同，跨机整机迁移用 `migration`。
