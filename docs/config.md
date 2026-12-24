# 配置参考（全键）

> 两份配置、两个所有者：**引擎配置**（`--config` 指向的 JSON，如 `<workbench>/engine.json`）
> 回答「这个进程怎么跑」；**代理配置**（`SAFKC_AGENT_CONFIG` 指向的 JSON，如
> `<workbench>/config/agent.json`）回答「这台部署的机器/角色/章程是什么」。两份的
> 合法键集合不同：写错段或键，启动即 `ConfigError` 拒起（fail-closed），不会静默忽略。
> 校验器：`python -m super_agent.cli inspect`（只读解析报告）；完整链路预检见
> `python -m super_agent.bootstrap check --root <root>`（只读，逐项报告缺什么）。

## 1. 引擎配置（`--config`，如 `engine.json`）

顶层键：`state_dir` `mode` `role` `display_tz` `workspace_root` `wss_production_state_root`
`legacy_state_dir` `schema_version` `paths` `bus` `github` `engine` `sources` `readapi`
`workbench_ui` `store` `logs` `retention` `backup` `rotation`。

### 1.1 顶层标量

| 键 | 默认 | 含义 |
|---|---|---|
| `mode` | `observe` | `observe`＝只读（external_actions 恒 0）；`assist`＝确定性快通道生效 |
| `role` | `supervisor` | 本进程角色名（裁决归属用） |
| `state_dir` | `data` | 运行态根；可被 `--state-dir` 覆盖（隔离运行） |
| `display_tz` | `Asia/Shanghai` | 事件时间显示时区 |
| `workspace_root` | — | 文件监听/工作区锚点；fleet 子进程由 spec.cwd 覆盖 |
| `wss_production_state_root` | — | 隔离基线；不设时取 state_dir 自身 |
| `legacy_state_dir` | `""` | 旧根；**必须显式声明**才只读回退，不按目录名反推（#140） |

### 1.2 `paths`

| 键 | 含义 |
|---|---|
| `state_dir` | 同顶层（冗余位，两处一致） |
| `engine_state_dir` | 引擎读写的状态根（github_cache 等的锚） |
| `project_env_dir` | 项目环境档案目录；派单时打一行指针 |
| `sessions_dir` | 会话 wire 根（#166） |
| `trash_root` | 回收根 |

### 1.3 `bus`（WSS 总线客户端地址）

| 键 | 默认 | 含义 |
|---|---|---|
| `host`/`port` | `127.0.0.1`/`58800` | daemon 地址；headless 子进程只连不绑 |
| `timeout_s` | `2.0` | 连接超时 |

### 1.4 `github`（采集/写回）

| 键 | 默认 | 含义 |
|---|---|---|
| `source` | `none` | `none`/`fixture`/`live`；live 需 `repo` 与 token |
| `repo` | `""` | `owner/name`；单仓模式唯一真源 |
| `projects` / `projects_file` | `{}`/`""` | 多项目登记表（key→owner/name） |
| `allowlist_file` | `""` | 项目策略表路径（写操作的第二道门） |
| `poll_interval_s` | `60` | 引擎轮询间隔 |
| `on_hold_labels` | `["stage:on-hold"]` | 列单过滤的挂起标签 |
| `max_issues` | `100` | 一轮最多处理的活单 |
| `max_comments_per_issue` | `50` | 单轮单 Issue 评论预算 |
| `max_comment_pages` | `10` | 增量读页预算（#127/#128） |
| `etag_cache` / `local_cache_ttl_s` | `true`/`300` | 列表缓存 |
| `max_concurrent` | `3` | 抓取并发 |
| `token_file` / `token_env` | — | 凭据指针；**fleet 子配置中会被剥离**（项目凭据走 allowlist 条目的 `credential`） |
| `fixture` | `""` | source=fixture 时的样本路径 |

### 1.5 `engine`

| 键 | 默认 | 含义 |
|---|---|---|
| `supervisor_sid` / `supervisor_keys` | `""`/`["supervisor"]` | 监督会话身份（裁决归属、守护巡检） |
| `session_state_dir` | — | sessions.json 落点；fleet 子进程=项目 runtime 根 |
| `session_events_path` | `""` | 会话事件流 |
| `project_allowlist` | `""` | 项目策略表（fleet 子进程=runtime 内一份） |
| `session_archive_cmd` | `{python} -m super_agent.cli recycle archive {sid}` | 关单归档命令 |
| `at_service` | `on` | AT 问卷服务；fleet 子进程强制 `off` |
| `at_question_port` | `58731` | AT 页端口（控制面腿） |
| `creation_mode` | `pm_created` | 会话创建模式（pm_created 不自动建会话） |
| `cooldown_s` | `900` | 动作冷却 |
| `release_timeout_s` | `1800` | 等待释放超时 |
| `archived_crosscheck` | `true` | 归档后交叉核对 |
| `max_closed_thread_checks` | `10` | 关单对账的线程核查上限 |
| `worker_liveness_enabled` / `_rounds` / `_interval_s` | `false`/`2`/`60` | 工人存活巡检 |
| `allow_empty_cursor` | `false` | 空游标即拒（防读空） |
| `model_profiles_path` / `charter_root` / `workbench_root` / `lwa_root` | `""` | 各私有锚点（通常由 agent.json 侧配置） |

### 1.6 其余段

`store`（`max_event_lines`/`max_outbox_lines`/`outbox_stale_s`）、`logs`
（`events_max_lines`/`wss_events_max_bytes`/`outbox_max_lines`/`ledger_split`）、
`retention`/`backup`/`rotation`（轮转与备份参数）、`readapi`/`workbench_ui`
（控制面监听腿；fleet 子配置中整段剔除）、`sources`（插件命名空间，
`<provider>.options` 收项目级选项如 `credential_ref`）。

## 2. 代理配置（`SAFKC_AGENT_CONFIG`，如 `config/agent.json`）

私有部署层；键→环境变量可覆盖（右列）：

| 键 | 环境变量 | 默认/说明 |
|---|---|---|
| `paths.state_dir` | `SESS_EVENTS_STATE_DIR` | 会话事件状态根 |
| `paths.engine_state_dir` | `SAFKC_ENGINE_STATE_DIR` | 引擎状态根（github_cache 锚） |
| `paths.project_env_dir` | `SAFKC_PROJECT_ENV_DIR` | 项目环境档案目录 |
| `paths.sessions_dir` | `SESS_WIRE_ROOT` | 会话 wire 根 |
| `github.projects` | — | 多项目表（key→owner/name） |
| `github.projects_file` | `SAFKC_PROJECTS_FILE` | 上表的文件形式 |
| `github.allowlist_file` | `SAFKC_ALLOWLIST` | 项目策略表；声明值优先，未声明时推导 `<root>/allowlist.json`（存在才用） |
| `github.token_env` | — | `GITHUB_TOKEN` |
| `github.token_file` | — | `<checkout>/auth/github.env` |
| `legacy_state_dir` | — | 旧根声明（#140） |
| `agent.session_root` | `SAFKC_SESSION_ROOT` | 长命会话创建根（#166；空=拒绝并点名此键） |
| `engine.session_archive_cmd` | `SAFKC_ARCHIVE_CMD` | 关单归档命令 |
| `engine.supervisor_sid` | `SAFKC_SUPERVISOR_SID` | 监督 sid |
| `quota.config_file` | `DEV_QUOTA_CONFIG` | 开发配额表 |
| `quota.cores_dir` | `DEV_QUOTA_CORES_DIR` | 配额核目录 |
| `models.profiles_file` | `SAFKC_MODEL_PROFILES` | 模型画像表 |
| `charter.root` | `SAFKC_CHARTER_ROOT` | 章程根（历史键） |
| `charter.baseline_root` | `SAFKC_CHARTER_BASELINE` | 基线章程根（缺=随包） |
| `charter.supplement_root` | `SAFKC_CHARTER_SUPPLEMENT` | 工作台补充层 |
| `charter.repo_root` | `SAFKC_CHARTER_REPO` | 工作仓层（缺=同 supplement） |
| `charter.project_root` | `SAFKC_CHARTER_PROJECT` | 项目层根；未设=`<项目cwd>/.kimi/rules` |
| `charter.project_prefixes` | — | 项目→层根映射 |
| `charter.map` | — | 私有前缀→章程叶映射（引擎默认图之外的补充） |
| `charter.contract_file` | `SAFKC_CHARTER_CONTRACT` | 会话契约文件（缺=随包） |
| `roles.prefixes` | `SAFKC_SUPERVISOR_ALIASES` | 监督别名 |
| `autostart.tasks` | — | 计划任务名表（如 `wss_bus`/`decide_watch`） |

另收工作台私有节（引擎配置不认这些键，写进 agent.json 无副作用也不生效——别混）：
`engine.supervisor_keys`、`ctx_gate`（六线阈值，见 `docs/ctx_gate.md`）、
`models`、`quota`、`autostart.tasks`。

## 3. 项目策略表（`allowlist.json`）

```json
{
  "schema_version": 1,
  "defaults": {"mode": "observe", "creation_mode": "pm_created"},
  "projects": {
    "<key>": {
      "repo": "owner/name", "cwd": "<abs path>",
      "mode": "assist", "creation_mode": "pm_created",
      "issues": [1, 2], "actions": ["collect", "bind"],
      "roles": ["worker", "qa", "pm"], "at_mode": true,
      "rules_root": "<abs path>", "credential": "<name|abs file>",
      "model_profile": "<name>", "agent_runtime": "kimi_code",
      "source": {"provider": "github", "options": {}}
    }
  }
}
```

字段语义：
- `issues`＝**写入门**：Issue 号必须在表内才可写；空表=全拒。**`issues` 缺省=开放**。
  引擎每轮把活集同步进 overlay（`allowlist.sync_issues`），新单自动入表。
- `actions`＝动作门：`bus_inject`/`collect`/`bind`/`archive`/`reconcile`；不在列即拒。
- `mode`＝`observe`/`assist`；`roles`＝可派角色。
- `credential`＝**指针**（名字或绝对路径文件），never key material。
- 策略表在引擎加载与 `build_child_config` 时经 `allowlist_validate.validate` 校验
  （库校验，无独立 CLI；非法条目带字段名拒）。策略拒答文案以 "not allowlisted"
  结尾（调度器/ doctor 按此匹配，改文案要连改匹配方）。

## 4. 机队 spec 表（`fleet_specs.json`）

`{key: ProjectSpec.manifest | allowlist 条目}` 两种形状都收（有 `mode/actions/issues`
等策略字段即按 allowlist 条目解析）。键全集见 `python -m super_agent.project_process
--print-config` 输出。关键字段与 §3 相同，另有：`cwd`（项目检出，绝对）、
`rules_root`（项目层根）、`credential_ref`（=allowlist 的 `credential`）、
`at_mode`、`model_profile`、`agent_runtime`。子进程 config 由
`build_child_config(spec, runtime_root, base=...)` 生成：`github.repo`/`state_dir`/
`workspace_root` 等以 spec 为准覆盖 base；`readapi`/`workbench_ui` 剔除；
`at_service=off`；token 指针剥离（项目凭据走 `sources.github.options.credential_ref`）。

## 5. 模型画像与配额（工作台文件）

- `models.profiles_file` → 模型画像表：`<profile>` → provider/model/effort。
  选用：`python -m super_agent.pick_worker_model --profile <name>`（引擎自带；工作台另有同名工具时以部署为准）。
- `quota.config_file` → 开发配额表（`dev_quota.json`）：按角色/项目的限额。

## 6. 环境变量一览

| 变量 | 用途 |
|---|---|
| `SAFKC_AGENT_CONFIG` | 代理配置路径（**已开 shell 可能仍指旧根——显式传**） |
| `SAFKC_WORKBENCH` | 工作台根：单变量推导 `<root>/config/agent.json`、`<root>/allowlist.json`、`<root>/data` |
| `SAFKC_ALLOWLIST` / `SAFKC_REPO` | 策略表覆盖／引擎检出（启动脚本注入；有根时 allowlist 默认已推导） |
| `GITHUB_TOKEN` | 引擎回路唯一认的 token（私有仓匿名读=404） |
| `PYTHONPATH=<engine checkout>` | 子进程从项目 cwd 解析 super_agent 的唯一途径 |
| `WSS_BUS_PORT` | 总线端口覆盖（默认 58800） |
| `KIMI_CODE_HOME` | 控制台服务端主目录（token/实例） |
| `SAFKC_ROOT` | rules_selfcheck 类工具的引擎根覆盖 |
| 第 2 节各键的 `ENV` 列 | 对应 agent.json 键的覆盖 |

## 7. 配置怎么错算错

- 引擎配置出现未知段/键 → `ConfigError`（列出允许集），拒起。
- `ctx_gate.thresholds` 非法值 → WARN 一行＋该项/整节回退默认（`docs/ctx_gate.md`）。
- fleet 子配置带监听腿/端口请求 → S1 拒绝清单命中，cmd_run 拒起（#155 preflight）。
- agent.json 损坏 → 做任何事之前失败并打印路径（console/工具统一 rc=2）。

## 8. 升级说明与兼容窗口（N-05 / display_tz）

- **引擎配置的 `workbench_ui.session_days` / `max_failures` / `lockout_minutes`**：
  实际值只从 `<root>/config/workbench_ui.json` 读取。当前兼容发布窗口内，engine 配置里
  仍接受这三键，但 doctor、`bootstrap check` 与配置页逐项发
  `legacy_ui_engine_key` WARN（点名目标 `config/workbench_ui.json`），页面将它们标为
  「不生效」。迁移命令：

  ```bash
  python -m super_agent.workbench_ui_legacy preview --root <root>
  python -m super_agent.workbench_ui_legacy apply --root <root> --confirm
  ```

  网页端用配置写操作的 `legacy_ui_keys_migrate` preview/apply（同一事务写 UI 文件并
  从 engine 移除三键；与 UI 已有值冲突时先展示 diff，需显式 `overwrite_ui=true`）。
  下一发布版本会从 engine `ALLOWED_KEYS` 删除这三键并对残留键报专用
  `legacy_ui_keys` 错误；升级前请先完成迁移。

- **agent 配置的 `display_tz`**：这是历史死键，实际显示时区在 engine 配置（默认
  `<root>/engine.json` 或启动 `--config`）。`display_tz_update` 写入实际 engine 文件、
  在同一事务里移除 agent 中的旧键，并返回 `saved_value` / `effective_value` /
  `restart_required`。修复命令：

  ```bash
  python -m super_agent.workbench_config_display --root <root> --set display_tz=UTC --confirm
  ```

## 9. 配置包（schema v3）与迁移说明

配置包是一个 JSON 文档，由配置中心导出、预览、恢复。它只覆盖配置项
（agent / engine / allowlist 及其 overlay / 项目登记 / 模型档案 / 角色配置 /
`workbench_ui` / 规则 / 凭据），**不含运行态数据**；整机数据迁移请用磁盘完整迁移包
（`python -m super_agent.migration`），与配置包格式不同。

### 9.1 包结构

顶层字段：`schema_version`（当前 `3`）、`package_kind`（`config`）、
`format_revision`（`1`）、`created_at`、`code_commit`、`include_sensitive`、
`deletions`（显式点路径删除）、`members`（权威清单）、`files`、`rules`、`auth`
（仅敏感包）、`readme`。

每个 `members[]` 成员记录 `kind`、`source_binding`、`target_binding`、`sensitive`、
`sha256`、`bytes`、`payload_key`。`kind` 允许：`agent`、`engine`、`allowlist`、
`allowlist_overlay`、`gh_projects`、`model_profiles`、`roles`、`workbench_ui`、
`rule`、`auth`。

绑定语法：根内成员用相对路径（`root://…`）；根外成员用 `external:<kind>`
（`engine` / `allowlist` / `overlay` / `gh_projects` / `model_profiles` / `roles` /
`rules` / `auth`）。运行态目录（`data/`、`state/`、`sessions/`、`backups/`、
`trash/`）与目录目标一律拒绝（`forbidden_member`）。

普通包不含 `auth/` 与 `workbench_ui.password_hash`；敏感内容仅在显式
`include_sensitive=true` 导出时出现，并在 README 顶部带敏感横幅。预算：整包
4 MiB、单成员 512 KiB、成员 500 个、单层规则 200 个；超限导出报
`package_budget_exceeded`。

### 9.2 CLI

```bash
python -m super_agent.workbench_config_cli export --root <root> --out <package.json>
python -m super_agent.workbench_config_cli preview --root <root> --package <package.json> \
  [--remap <kind>=<path> ...]
python -m super_agent.workbench_config_cli apply --root <root> --package <package.json> \
  --plan-hash <hash> --confirm [--remap <kind>=<path> ...]
```

- `export`：可选 `--engine <配置>`、`--include-sensitive`。写出的包文件权限 `0600`
  （新建父目录 `0700`）；stdout 输出 JSON 摘要（路径、成员计数、敏感标记、字节数）。
- `preview`：零写入，返回 `plan_hash` 与成员 diff/evidence。外部成员（`external:*`）
  必须带 `--remap` 给出目标路径，否则 `unresolved_binding`；remap 也接受
  `--remap <旧路径>=<新路径>`。`--deletions <点路径>` 追加显式删除。
- `apply`：必须带 `--plan-hash`（与 `preview` 输出一致）与 `--confirm`。包内容、
  选项或目标文件 revision 变化后哈希不匹配，报 `plan_hash_mismatch`，需重新预览。
  多文件写入在同一事务内提交，任一失败整批回滚。
- 网页端同一能力走配置写操作 `config_import` 的 preview/apply。

确认旗标（预览/应用阶段按需强制）：敏感包 apply 需 `--include-sensitive`；
旧版 v2 包 apply 需 `--allow-legacy-v2`；覆盖目标已有 `workbench_ui.password_hash`
需 `--confirm-sensitive-overwrite`；凭据指针变更需 `--confirm-credential-change`。
输出中外部目标路径按安全标签脱敏。

### 9.3 旧版 schema v2 包

只允许既有白名单成员；未知/禁止/越界/运行态路径报 `unknown_member`、
`forbidden_member`；外部声明指向根外且 basename 有歧义时报
`legacy_external_ambiguous`。v2 包只能预览并需显式 `allow_legacy_v2` 才能 apply；
其它版本号报 `unsupported_package_version`。

## 10. 网页配置闭环、签名计划与维护锁（M3）

### 10.1 页面与路由

- `GET /config/write`：配置与写操作页。能力注册表（来源、当前有效值、重启级别、
  待重启状态、只读项）与四端口表由同一注册表驱动；每个写/导入/导出操作都有真实
  `<form method="post">` 与提交按钮，无 JavaScript 即可完成 preview → confirm →
  apply。表单带隐藏 `csrf` 字段（`workbench_ui_csrf.value/matches`），action 与
  API 示例由当前请求 origin 生成。
- `POST /config/write/<operation>/preview`：按字段类型解析表单（逗号列表→数组、
  布尔/整数/浮点转换、JSON 对象），返回规范化 plan、逐文件 diff、`plan_hash` 与
  签名 `plan_token`；预览页只显示成员/差异/哈希/敏感掩码，不把上传正文或密钥放进
  隐藏字段。
- `POST /config/write/<operation>/apply`：需隐藏 `csrf`、`plan_token` 与
  `confirm=true`；校验 HMAC 与有效期，重读目标并重算计划；字段/operation/目标
  revision/包哈希不一致返回 `plan_stale`，要求重新预览。项目凭据的明文只在服务端
  内存中从 preview 暂存到 apply 一次性使用，不落盘、不回显。
- 既有 JSON API `/api/config/<operation>/preview.json|apply.json` 与
  `X-SAFKC-WRITE` 保持不变。
- `GET /config/credentials`：独立受保护的项目凭据页面，提供
  `project_credential_set/clear` 表单；预览只显示项目、目标路径与掩码。
- `POST /config/import/upload`：`multipart/form-data` 上传（标准库解析），字段
  `kind=config|ledger|rules`、`file`。上传只做校验与暂存，与 preview 分离。
- `POST /config/export/<config_export|ledger_export>`：返回附件下载（固定文件名
  `safkc-config-package.json`、`safkc-config-package-sensitive.json`、
  `safkc-ledger-export.jsonl`）；敏感导出必须 POST＋CSRF＋`confirm=true`，GET
  敏感导出返回 `post_required`。

### 10.2 上传、下载与路径边界

- 暂存目录由解析后的运行态根派生：`<state-dir>/config-import-staging/<16位hex>`，
  目录权限 `0700`、`payload.bin`/`meta.json` 权限 `0600`；state_dir 依次取
  `--state-dir`（`store.root`）、agent `paths.engine_state_dir/state_dir`、engine
  `state_dir`，最后 `<root>/data`。
- 预算：multipart 段落/文件数/单文件 4 MiB/总包 4 MiB+64 KiB 均先校验
  `Content-Length` 再累计正文；超限返回 413。
- 上传成功后 preview 失败或 apply 结束立即清理暂存；未引用且超过 24 小时的暂存项
  在下一次上传或服务启动时清理，仅处理 `config-import-staging` 下符合 id 形状且
  `meta.json` 自证的登记成员。
- 磁盘包只接受 import roots（默认 `<root>/backups` 与 `<root>/incoming`，环境变量
  `SAFKC_CONFIG_IMPORT_ROOTS` 可覆盖）内 resolve 后仍在根内的文件；拒绝任意绝对
  路径与 `..`，错误只给安全标签与原因。

### 10.3 端口与能力

- 共享模块 `super_agent/listener_config.py` 定义四个 loopback 端口
  （`bus.port` 58800、`engine.at_question_port` 58731、`readapi.port` 58732、
  `workbench_ui.port` 58733）的 host/port/enabled 规则；`config_validation`、
  `workbench_leg`、`readapi` 与 AT 服务共用。端口必须为 1–65535 整数（bool 拒绝）；
  `readapi`/`workbench_ui` host 只允许 loopback，enabled 保留
  `off/none/0/false` 词汇。非法 readapi/AT 端口进入禁用健康行，不静默回退默认。
- 冲突分 `config_duplicate`（配置内启用腿重复）与 `port_in_use`（只读 TCP 探测
  被其他进程占用，不杀进程）；当前进程合法持有（`note_bound`）不算外部冲突；
  重启前旧端口标为待重启；关闭腿只显示状态不阻断。
- 可写操作覆盖：`engine_update`（display_tz、四端口与其它已验证运行配置）、项目
  增改删（cwd/mode/creation_mode/issues/actions/roles/at_mode/rules_root/
  agent_runtime/source/credential 指针，credential 变更需
  `confirm_credential_change=true`）、`gh_projects_update`（跨源 repo 冲突检查）、
  模型全局/项目覆盖/清除/worker rotation（项目级拒绝）、`ctx_gate_update`、
  `role_update`、导入导出与项目凭据。角色动作策略为代码只读。

### 10.4 同根维护锁

- 运行态根下 `maintenance.lock` 记录 `job_id`/所有者 pid 与 cmdline hash/时间；
  配置 preview/apply/import、凭据 set/clear、迁移恢复与迁移 apply 都检查该锁，
  占用时返回 `maintenance_busy`。异常退出的残留锁按现有进程身份规则识别，不直接
  删除未知锁。
- 迁移准备：target 父目录必须存在、可写且在允许迁移目的地（环境变量
  `SAFKC_MIGRATION_DESTINATIONS` 可扩展）内；空/不存在 target 在父目录使用
  `.safkc-target-<规范化目标路径哈希>.lock`，不为放锁创建目标根；目标已有运行态时
  同时持路径锁与目标运行态维护锁；恢复确认后持锁直至完成或失败回滚。
- 网页 apply 在获取维护锁后再次校验 plan token/hash 与所有原始 revision，漂移即
  返回 `plan_stale`。


## 11. 完整迁移任务、跨机/同机流程与真实启动（M4）

完整迁移复用现有 `migration` 服务（`migration.export`/`deployment_export.export`、
`deployment_preview.preview`、`migration.restore`/`migration_restore.import_package`），
网页与 CLI 共享 manifest、既有路径绑定/remap、冲突判断与回滚结果；配置包
`config_export/import` 不是完整迁移器。

### 11.1 包内容增补

- 既有 `control/` 继续覆盖根内 `config/`、engine、tracked allowlist 与根内 overlay、
  `rules/` 与项目层；新增根外 allowlist/overlay、`gh_projects`、模型画像表与角色表
  为 manifest 成员（`control/external/<kind>.json`，记录 `kind`/`binding`），按既有
  规则 `--remap allowlist=<path>`、`overlay=`、`gh_projects=`、`model_profiles=`、
  `roles=` 落点，并同步改写 `config/agent.json`（及 engine 中存在时的声明）。
- 路径改写覆盖 allowlist 项目的 `cwd`、`rules_root`、provider 注册表中声明为路径的
  `source.options`；`credential`/`credential_ref` 不按路径猜测。旧路径到新路径的
  remap 与 `alpha.cwd=` 形式都接受；项目规则目录随项目 remap 移动。
- 普通完整迁移包剥离 `workbench_ui.password_hash`（保留其他 UI 字段）；显式
  `include_sensitive=true`（CLI `--include-auth` 等价敏感）才包含密码哈希与
  auth base64 载荷。先 `init` 的目标根产生的同名冲突仍逐个列出并拒绝整单。

### 11.2 跨机两阶段与目标机恢复

1. **源机导出**：在源机页面 `/migration` 选「源机导出」预览并确认，或使用
   `python -m super_agent.migration export --root <source> --out <dir> [--include-auth]`。
   worker 只在 `launcher_stop.stop()` 成功停止源引擎（或源未运行）后导出 full 包，
   manifest 校验通过才完成；包位于 controller 运行态根
   `migration-jobs/<job_id>/package`（状态文件给出 `package_ref`/`package_hash`）。
   源引擎停止后源页面不可访问，用
   `python -m super_agent.migration status --root <source> --job <job_id> [--json]`
   读取源 controller 权威状态。
2. **可信传输**：用户自行通过可信通道把整个包目录复制到目标机允许的
   `<bootstrap>/incoming/<name>`（或 `<root>/backups/<name>`）；方案不内置网络传输。
3. **完全干净目标机（官方 CLI，推荐）**：不先 `init` 目标根：

   ```bash
   python -m super_agent.migration restore --package <包目录> --target <空或新根> --dry-run
   python -m super_agent.migration restore --package <包目录> --target <同一新根> --yes [--remap ...]
   ```

   dry-run 展示 `conflicts`/`unresolved`/`rewritten_files` 且不创建目标根；
   restore 成功输出 `start_spec`（`argv`/`env`/`display_command`），启动后检查
   `health.json`、`code_commit`、有效 engine 配置、`workbench_ui.url` 与页面可访问性。
4. **使用网页的干净目标机**：`init` 并启动一个独立 **bootstrap** 工作台根，打开
   `/migration`；选 incoming 包、空/不存在的 target 与 remap 预览，确认后 worker
   在后台恢复并启动 target，结果写入 target 运行态根的只读
   `migration-receipt.json`（最终状态、job_id、包哈希、脱敏后的目标页面地址、
   postcheck）。target 根只读取该完成副本，不写 job 状态；bootstrap 页面恢复期间
   可继续 GET 并读取 controller `status.json`。不要把 target 根先 `init`。

### 11.3 同机新根/remap 与端口调整

同一任务类型 `clone`（controller_root＝source）：target 必须为空或不存在；源停止、
full export、恢复、启动 target 在同一 job 完成，支持 `cwd`/`rules_root`/
`source.options` 与 allowlist/overlay/gh/模型/角色 remap，以及 dotted 端口调整
（如 `workbench_ui.port=59001`、`readapi.port=...`、`bus.port=...`、
`engine.at_question_port=...`）。源根不删除；成功后源保持停止，失败回滚时尽量重启
源并报告回滚/重启不完整（`manual_needed=true`）。

### 11.4 任务状态、锁与 worker

- `python -m super_agent.migration_worker --root <controller> --job <id>
  [--runtime-root <dir>]` 是独立后台 worker；网页 confirm 后自动 detached 启动。
  状态机：`previewed → confirmed → stopping → exporting/restoring → starting →
  completed/failed`，唯一权威文件为 controller 解析运行态根（优先实际
  `--state-dir`，否则有效 `state_dir`，不硬编码 `data/`）下
  `migration-jobs/<job_id>/status.json` 与 `events.jsonl`。
- 锁：job 锁、controller 单任务锁、source 维护锁、target 父目录路径锁
  （`.safkc-target-<hash>.lock`）与 target 运行态维护锁；获锁后重算 plan 与
  revisions，不一致返回 `plan_stale`；target restore 前再次确认非存活与干净。
- worker 停止只调用 `launcher_stop.stop()`（不按提交 pid/命令行杀进程）；启动只调用
  `start_spec()`（不执行浏览器文本，不依赖包内 scripts）：`argv` 固定为
  `<sys.executable> -m super_agent.launcher --config <恢复后 engine> --state-dir
  <恢复后运行态根> --allowlist <恢复后 allowlist> run`，`env` 设置
  `SAFKC_WORKBENCH`/`SAFKC_AGENT_CONFIG`/`SAFKC_ALLOWLIST`（有角色表 remap 时附
  `SAFKC_ROLES_FILE`），先移除继承的 `agent_config_keys.ENV` 路径覆盖；凭据环境变量
  值不写入 display/日志/任务状态。
- 任务文件不记录访问 token、登录密码哈希或 auth 正文；`plan.json`/`request.json`
  只含执行所需的路径引用、布尔选项与 plan 哈希，`status.json`/events 使用安全标签，
  completion receipt 的页面地址已去除 `?t=` 令牌。
