# 配置参考（全键）

> 本页按「每个文件认哪些键、值从哪来、改完要不要重启」组织。
> 所有配置校验都是 fail-closed：未知键、类型错误、越界端口都会让加载/保存/启动失败，
> 不会静默忽略。只读预检：
>
> ```bash
> python -m super_agent.cli inspect --root <root>
> python -m super_agent.bootstrap check --root <root> --json
> ```

## 1. 配置文件总览

| 文件 | 默认位置 | 谁读 | 重载语义 |
|---|---|---|---|
| 引擎配置 `engine.json` | `<root>/engine.json`（`--config` 或 `SAFKC_ENGINE`） | 引擎进程 | 启动读一次，改后需重启 |
| 代理配置 `agent.json` | `<root>/config/agent.json`（`SAFKC_AGENT_CONFIG`） | 加载器与各工具 | 每次按需读取，路径投影见 §2.2 |
| 项目策略表 `allowlist.json` | `<root>/allowlist.json`（`github.allowlist_file` 或 `SAFKC_ALLOWLIST`） | 引擎白名单 | 引擎每轮热重载（§9.1） |
| 本地覆盖 `allowlist.local.json` | 同目录 `<stem>.local.json` | 引擎白名单 | 随 tracked 一并重载 |
| 项目登记 `gh_projects.json` | `github.projects_file`，否则 `<root>/config/gh_projects.json` | 项目名→仓库表 | 读取时生效 |
| 模型画像表 `model_profiles.json` | `engine.model_profiles_path`，否则 `models.profiles_file`，否则 `<root>/config/model_profiles.json` | 调度与模型选择 | 每次选择时读取 |
| 角色表 `roles.local.json` | `$SAFKC_ROLES_FILE`，否则 `<检出目录>/config/roles.local.json` | 角色/评论前缀 | 读取时生效 |
| 网页与登录 `workbench_ui.json` | `<root>/config/workbench_ui.json` | 页面服务 | 页面服务读取 |
| 全局凭据 `auth/github.env` | `<root>/auth/github.env` | 引擎/CLI | 启动/读取时解析 |

「引擎配置」回答这个进程怎么跑；「代理配置」回答这台部署的机器、角色与章程锚点。
两份的合法键集合不同：**`workbench_ui`、`readapi`、`bus` 等监听段只认引擎配置**；
写进 `config/agent.json` 会被严格校验器按未知键拒绝，启动报错（不再有「被丢弃或顺带
生效」的旧行为）。`config/allowlist.json`、`gh_projects.json`、`model_profiles.json`、
`roles.local.json` 各由自己的校验器负责。

## 2. 来源与优先级

### 2.1 根与文件定位

- 工作台根只由三处之一决定：`--root` → `$SAFKC_WORKBENCH` → 带证据反推（见
  `README.md` 步骤 3）。
- 设了根时，`agent.json`、`allowlist.json`、`engine.json`、运行态 `data/` 都从根推导；
  `SAFKC_AGENT_CONFIG`、`SAFKC_ALLOWLIST`、`SAFKC_ENGINE` 可显式覆盖。
- `github.allowlist_file` 声明值在引擎加载器里**原样使用**（相对值按进程当前目录解释）；
  工作台写操作把相对路径按根锚定。文档与部署统一写绝对路径。
- 项目级 `allowlist.json` 的 `overlay`（`<stem>.local.json`）与 tracked 文件同目录。

### 2.2 代理配置的投影与环境覆盖

优先级：**环境变量 > 文件 > 默认值**。`agent_config.overrides()` 只把下列键投影进
引擎配置（未列出的键不投影，由各自消费者直接读取代理配置或环境变量）：

| `agent.json` 键 | 环境变量 | 投影到引擎配置 |
|---|---|---|
| `paths.state_dir` | `SESS_EVENTS_STATE_DIR` | `state_dir`；同时作为 `engine.session_state_dir` 的缺省 |
| `paths.engine_state_dir` | `SAFKC_ENGINE_STATE_DIR` | `state_dir`（在上一行之后覆盖） |
| `paths.project_env_dir` | `SAFKC_PROJECT_ENV_DIR` | `paths.project_env_dir` |
| `github.projects` | — | `github.projects` |
| `github.projects_file` | `SAFKC_PROJECTS_FILE` | `github.projects_file` |
| `github.allowlist_file` | `SAFKC_ALLOWLIST` | `engine.project_allowlist` |
| `engine.session_archive_cmd` | `SAFKC_ARCHIVE_CMD` | `engine.session_archive_cmd` |
| `engine.supervisor_sid` | `SAFKC_SUPERVISOR_SID` | `engine.supervisor_sid` |
| `engine.supervisor_keys` | — | `engine.supervisor_keys` |
| `engine.workbench_root`（旧名 `lwa_root` 解析后） | — | `engine.workbench_root` |
| `engine.model_profiles_path`（或解析自 `models.profiles_file`） | `SAFKC_MODEL_PROFILES` | `engine.model_profiles_path` |
| `engine.charter_root` | `SAFKC_CHARTER_ROOT` | `engine.charter_root` |
| `legacy_state_dir` | — | `legacy_state_dir` |

其余代理键由消费者直接读取，各有环境变量覆盖（映射表在 `agent_config_keys.ENV`）：
`paths.sessions_dir`（`SESS_WIRE_ROOT`）、`paths.trash_root`、`github.token_env` /
`token_file`（凭据指针，值不落盘）、`github.project_credentials_dir`、
`agent.session_root`（`SAFKC_SESSION_ROOT`）、`models.profiles_file`
（`SAFKC_MODEL_PROFILES`）、`quota.config_file`（`DEV_QUOTA_CONFIG`）/
`quota.cores_dir`（`DEV_QUOTA_CORES_DIR`）、`charter.baseline_root` /
`supplement_root` / `repo_root` / `project_root` / `contract_file`（`SAFKC_CHARTER_*`）、
`charter.project_prefixes` / `map`、`roles.prefixes`（`SAFKC_SUPERVISOR_ALIASES`）、
`autostart.tasks`、`ctx_gate.*`、`retention`、`backup`。

## 3. 引擎配置（`--config`，如 `engine.json`）

允许的顶层键：`role` `mode` `state_dir` `legacy_state_dir` `display_tz`
`schema_version` `paths` `bus` `github` `store` `logs` `retention` `backup`
`engine` `workbench_ui` `readapi` `rotation` `workspace_root`
`wss_production_state_root` `sources`。任何其他顶层键或被点名段的未知子键都会被拒绝，
并给出近似拼写提示；以 `_` 开头的键是注释，在各层豁免。

### 3.1 顶层标量

| 键 | 默认 | 含义 |
|---|---|---|
| `mode` | `observe` | `observe`＝只读，`external_actions` 恒 0；`assist`＝确定性快通道生效 |
| `role` | `supervisor` | 本进程角色（裁决归属） |
| `state_dir` | `data` | 运行态根；`--state-dir` 可覆盖 |
| `legacy_state_dir` | `""` | 旧根**必须显式声明**才只读回退，不按目录名猜测 |
| `display_tz` | `Asia/Shanghai` | 事件显示时区；值必须是 `zoneinfo` 可解析时区 |
| `schema_version` | — | 兼容保留键；当前不参与行为分支 |
| `workspace_root` / `wss_production_state_root` | — | 工作区锚点 / 隔离基线 |
| `sources` | `{}` | 唯一插件命名空间：`<provider>.options` 为插件自有键 |

### 3.2 `paths` 与 `bus`

- `paths` 允许 `state_dir`、`engine_state_dir`、`project_env_dir`、`sessions_dir`、
  `trash_root`。`trash_root` 不迁移已有内容。
- `bus` 允许 `host`/`port`/`timeout_s`，默认 `127.0.0.1`/`58800`/`2.0`。端口必须是
  1–65535 的整数（`bool` 不算整数）。

### 3.3 `github`

允许键：`source`（`none`/`fixture`/`live`）、`repo`（`owner/name`）、`fixture`、
`projects`、`projects_file`、`allowlist_file`、`token_env`、`token_file`、
`poll_interval_s`、`max_issues`、`max_comments_per_issue`、`max_batches`、
`max_issue_rows`、`max_batch_rows`、`page_size`、`max_comment_pages`、
`delivery_recovery_every`、`on_hold_labels`、`etag_cache`、`local_cache_ttl_s`、
`max_concurrent`。`source=live` 缺 `repo` 会报错；token 是指针（环境变量或文件），
不是明文值。

### 3.4 `engine`

允许键：`allowlist`（事件类型白名单，默认 `["issue_comment.created"]`）、
`at_question_port`、`at_question_page`、`at_send`、`at_service`、`cooldown_s`、
`assignments`、`session_events_path`、`session_state_dir`、`workbench_root`、
`lwa_root`（同一事实的旧名，保留）、`session_console_path`、`project_allowlist`、
`creation_mode`（只接受 `pm_created`）、`archived_crosscheck`、
`model_profiles_path`、`charter_root`、`max_closed_thread_checks`、
`session_archive_cmd`、`supervisor_sid`、`supervisor_keys`、`release_timeout_s`、
`worker_liveness_enabled`、`worker_liveness_rounds`、`worker_liveness_interval_s`、
`allow_empty_cursor`、`pm_stall_rounds`、`at_stall_rounds`、`decide_watch_wait_s`、
`escalation_markers`、`user_markers`、`urgent_markers`、`launcher_stop_budget_s`。

`engine.allowlist`（读哪些事件类型）与项目策略表（能碰哪个项目/单/动作）是两个维度，
不合并。

### 3.5 监听腿与四端口

| 段 | 允许键 | 默认 |
|---|---|---|
| `bus` | `host` `port` `timeout_s` | `127.0.0.1` `58800` `2.0` |
| `engine` | `at_question_port` | `58731` |
| `readapi` | `enabled` `host` `port` | `127.0.0.1` `58732` |
| `workbench_ui` | `enabled` `host` `port` | `127.0.0.1` `58733` |

- 四端口（`bus.port`、`engine.at_question_port`、`readapi.port`、
  `workbench_ui.port`）必须是 1–65535 的整数；字符串、布尔、越界值拒绝。
- `readapi`/`workbench_ui` 的 `host` 只允许 loopback（`127.0.0.1`/`::1`/`localhost`）；
  非 loopback 拒绝。
- `enabled` 接受布尔或字符串（大小写不敏感）：关闭 `off`/`none`/`0`/`false`，
  开启 `on`/`true`/`1`/`yes`；其他值（含非布尔数字 `0`/`1`）校验拒绝，不静默回退
  默认端口。
- 配置内启用的腿撞同一端口报 `config_duplicate`；被其他进程占用报 `port_in_use`
  （只读探测，不杀进程）；当前进程合法持有不算冲突。
- 页面腿 bind 失败写入组件健康行 `last_error` 并清掉 `workbench_ui.url`，不再静默
  缺席。

> **兼容窗口 N-05**：`workbench_ui.session_days`、`max_failures`、`lockout_minutes`
> 在当前版本仍被接受但属于历史死键，实际值只读 `config/workbench_ui.json`；
> 审计/预检/配置页逐项打 `legacy_ui_engine_key` WARN 并标「不生效」。迁移见 §11。

### 3.6 其余段

- `store`：`max_event_lines`、`max_outbox_lines`、`outbox_stale_s`。
- `logs`：`events_max_lines`、`outbox_max_lines`、`wss_events_max_bytes`、
  `ledger_split`。
- `backup`：`max_total_gb`、`prune_mode`。
- `retention`、`rotation`：自由结构，由所属校验器检查（`workbench_retention` /
  模型画像表），本层不展开未知键。
- `sources`：插件段，唯一允许 `<provider>.options` 自由键的位置。

## 4. 代理配置（`config/agent.json`）

顶层与嵌套键由独立校验器 `agent_config_validation` 严格校验：

| 段 | 允许键 |
|---|---|
| 顶层 | `schema_version`（必须为 `1`，缺失按历史兼容接受并 WARN）、`legacy_state_dir`、`paths`、`github`、`engine`、`agent`、`quota`、`models`、`charter`、`roles`、`autostart`、`ctx_gate`、`retention`、`backup`、`display_tz` |
| `paths` | `state_dir` `engine_state_dir` `project_env_dir` `sessions_dir` `trash_root` |
| `github` | `projects` `projects_file` `allowlist_file` `token_env` `token_file` `project_credentials_dir` |
| `engine` | `session_archive_cmd` `supervisor_sid` `supervisor_keys` `lwa_root` `workbench_root` `model_profiles_path` `at_send` |
| `agent` | `session_root` |
| `quota` | `config_file` `cores_dir` |
| `models` | `profiles_file` |
| `charter` | `root` `baseline_root` `supplement_root` `repo_root` `project_root` `contract_file` `project_prefixes` `map` |
| `roles` | `prefixes` |
| `autostart` | `tasks` |
| `ctx_gate` | `ledger_file` `sessions_file` `thresholds`（六项，见 `docs/ctx_gate.md`） |
| `retention` / `backup` | 对象（由所属模块校验） |

- `schema_version` 非整数/布尔或不为 `1` 拒绝；未知顶层或嵌套键拒绝，报错带文件路径
  与完整点路径；`_` 开头注释键豁免。
- **`display_tz` 是历史死键**：接受但打 `display_tz_legacy` WARN，实际显示时区在
  engine 配置。迁移见 §11。
- `config/agent.json` 不接受 `workbench_ui`、`readapi`、`bus` 或端口字段；页面端口写
  `engine.json`。
- 损坏的 `agent.json` 在任何动作前失败并打印路径（工具统一 rc=2）。

## 5. 项目策略表（`allowlist.json`）与本地覆盖

### 5.1 文件结构

```json
{
  "schema_version": 1,
  "defaults": {"mode": "observe", "creation_mode": "pm_created"},
  "projects": {
    "<key>": {
      "repo": "owner/name",
      "cwd": "/abs/path/to/checkout",
      "mode": "assist",
      "issues": [1],
      "actions": ["collect", "reconcile", "bind"],
      "roles": ["worker", "qa"],
      "at_mode": false,
      "rules_root": "/abs/rules",
      "source": {"provider": "github", "options": {}},
      "credential": "<凭据名或绝对路径>",
      "model_profile": "<画像名>",
      "agent_runtime": "kimi_code"
    }
  }
}
```

- 顶层只允许 `schema_version`（必须 `1`）、`defaults`、`projects`（必填对象），
  `_` 注释键豁免。
- `defaults` 只允许 `mode`（`observe`/`assist`，默认 `observe`）与 `creation_mode`
  （只接受 `pm_created`）。
- 项目字段集合：`repo`（`owner/name`）、`cwd`（非空路径，必填）、`mode`、
  `creation_mode`、`issues`（默认 `[]`）、`actions`（默认 `["collect","reconcile"]`）、
  `roles`（默认 `["worker","qa"]`）、`at_mode`（bool，默认 `false`）、
  `rules_root`（字符串或 `{path, anchor}`，anchor 为 `cwd`/`workbench`）、
  `source`（provider 名或 `{provider, options}`）、`credential`、`model_profile`、
  `agent_runtime`、`credentials.git`、`max_active_writers`（兼容字段）。未知项目
  字段拒绝。

### 5.2 门语义

- 未登记的项目、单号或动作一律拒绝；拒绝原因以 `not allowlisted` 结尾。
- **`issues` 是写入门：Issue 号必须在表内才可写；空 `[]`＝全拒**（不是「缺省开放」）。
  引擎每轮把 GitHub 返回的开放且未挂起单号经 `sync_issues` 写入 overlay；tracked
  文件里的 `issues` 只是初始快照，手工加入的号码在下一轮会被覆盖。想看稳定拒绝用
  「项目名与仓库对不上」。
- `actions` 可选值：`collect` `reconcile` `send` `comment` `bind` `assign` `fetch`
  `archive` `reconcile_close` `close` `dispatch` `bus_inject` `create_worker`
  `create_qa`。`create_worker`/`create_qa` 在 `creation_mode` 下始终被拒
  （`creation_mode_forbidden`）。
- `mode=observe` 不执行任何外部动作。`credential` 是**指针**，不是密钥正文。

### 5.3 本地覆盖（overlay）

- 位置：同目录 `<stem>.local.json`（即 `allowlist.local.json`）。
- 只允许覆盖项目的 `repo`、`issues`、`actions`、`mode`、`roles`、`at_mode` 与
  `defaults.mode`；其余键继承 tracked 文件。overlay 不能引入 tracked 未定义的项目。
- tracked + overlay 合并后再次完整校验。overlay 损坏时报告错误并回退只用 tracked；
  tracked 损坏时引擎回退 `<state_dir>/allowlist.last-good`，首次就坏则拒启 rc=2。
- 删除 overlay 恢复单文件行为。

## 6. 项目登记（`gh_projects.json`）

```json
{"schema_version": 1, "projects": {"<项目键>": "owner/repo"}}
```

- 顶层只允许 `schema_version`、`projects`；与 `allowlist.json` 分开存放。
- 路径：`github.projects_file`，未声明时 `<root>/config/gh_projects.json`（或缺省回退）。
- 跨源检查：同一项目键在 `gh_projects` 与 allowlist 声明的 `repo` 不一致（大小写不敏感）
  即冲突，配置写操作拒绝保存（`gh_projects_update`，立即生效）。

## 7. 工作台文件：模型画像、角色表、网页与登录

### 7.1 模型画像表

- 路径解析顺序：`engine.model_profiles_path` → `models.profiles_file` →
  `<root>/config/model_profiles.json`。
- `schema_version` 支持 `1` 与 `2`；`rotation` 是非空列表，每项 `{model, effort}`；
  `profiles.<role>` 每项 `{model, effort}`（`thinking` 可选）。
- `schema_version: 2` 支持 `projects.<项目>.profiles.<角色>` 覆盖层；项目条目带
  `rotation` 整表拒收（轮换不分项目）。未知/缺字段整表拒绝，不半套生效。
- worker 模型来自 `rotation`，写 `profiles.worker` 是死键被拒；项目级 worker
  rotation 不支持。写操作：`model_update`、`model_project_clear`、
  `model_rotation_update`（均为下次调度生效）。

### 7.2 角色表

- 路径：`$SAFKC_ROLES_FILE`，否则 `<检出目录>/config/roles.local.json`（可在工作台根外）。
- 合法顶层键：`roles`、`user_agent`、`fixed_session_keys`、
  `fixed_session_prefixes`、`schema_version`。
- `roles.<symbol>` 字段：`aliases`（字符串或列表，不能占用内置名）、`prefix`
  （字符串）、`delivery_prefix`（字符串或 `null`）。未知顶层/字段/角色拒绝。
- 写操作 `role_update` 立即生效；未登记的回退到内置表。

### 7.3 网页与登录（`config/workbench_ui.json`）

```json
{"schema_version": 1, "workbench_ui":
  {"password_hash": "…", "session_days": 30, "max_failures": 5,
   "lockout_minutes": 15, "leftover_days": 7}}
```

| 键 | 默认 | 范围/说明 |
|---|---|---|
| `password_hash` | — | 敏感；PBKDF2-HMAC-SHA256 哈希，明文不落盘、不进日志/事件 |
| `session_days` | `30` | 1–3650 整数 |
| `max_failures` | `5` | 1–1000 整数 |
| `lockout_minutes` | `15` | 1–1440 数值 |
| `leftover_days` | `7` | 1–365 整数 |

- 未知键拒绝。密码通过独立登录流程 `/login` 设置（普通配置写操作不碰密码），
  忘记密码：删掉 `password_hash` 后用启动 `?t=` 令牌进入重设。
- 配置包导出：普通包剥离 `password_hash` 并保留其余 UI 字段；敏感包
  `include_sensitive` 才带哈希，覆盖已有哈希需 `confirm_sensitive_overwrite`，
  删除需 `deletions=["workbench_ui.password_hash"]` 加敏感确认；预览始终掩码。

## 8. 凭据（`auth/` 与项目凭据）

- 全局凭据：`<root>/auth/github.env`。项目凭据目录解析顺序：
  `github.project_credentials_dir` → `github.token_file` 绝对路径的父目录下
  `projects/` → `<root>/auth/projects`；文件名为 `<项目键>.env`。
- 页面 `/config/credentials` 提供 `project_credential_set` 与
  `project_credential_clear`：只写不读回，预览只显示项目、目标路径与掩码；明文只在
  服务端内存暂存到 apply，不落盘、不回显。文件权限 `0600`、目录 `0700`（Windows 继承
  ACL）。
- allowlist 的 `credential`、`credentials.git` 是指针与引用（helper/ssh 路径），不接受
  密钥正文。凭据指针变更需 `confirm_credential_change=true`。

## 9. 重载与重启语义

### 9.1 热重载（仅 allowlist）

引擎每轮开始前 `poll()`：触发条件是 mtime＋大小＋内容哈希；新内容完整校验后才替换。
校验失败：有上一份好副本则继续用并打 WARN，没有则 `config refused` rc=2。重载只影响
后续轮次，不影响正在跑的那一轮。`doctor` 只看文件，因此两种情况都报
`[FAIL] config-bad`。

### 9.2 需要重启的改动

`engine.json`、`config/agent.json` 在进程启动时读取；修改后重启引擎生效（页面写操作
会标注 restart 级别并显示「待重启」提示）。模型画像、角色表、`gh_projects.json`、
`workbench_ui.json` 在对应读取路径上重新读取。

### 9.3 网页写操作的重启级别

- **立即生效**（`immediate`）：`project_add`、`project_remove`、`project_update`、
  `role_update`、`gh_projects_update`、`ledger_import`、
  `charter_repo_root_update`、`charter_project_root_update`、
  `legacy_ui_keys_migrate`、`password_set`、`project_credential_set`、
  `project_credential_clear`。
- **需重启**（`restart`）：`display_tz_update`、`engine_update`、
  `trash_root_update`、`config_import`、`rules_import`。
- **下次调度生效**（`next_dispatch`）：`ctx_gate_update`、`model_update`、
  `model_project_clear`、`model_rotation_update`。
- **只读**：`ledger_export`、`config_export`、`charter_layers_view`。

## 10. 严格未知键与校验规则（汇总）

- 引擎配置：顶层/分段未知键拒绝，带近似拼写提示；`_` 注释键豁免；`sources` 是唯一
  插件自由命名空间。
- 数值校验覆盖布尔冒充整数、端口范围、host loopback、enabled 关闭词汇、`display_tz`
  时区、`github.source`、`creation_mode` 等；`ctx_gate.thresholds` 非法值 WARN 并整节
  回退默认（`docs/ctx_gate.md`）。
- 代理配置：顶层与嵌套未知键拒绝，报错带文件路径与完整点路径。
- 策略表、gh_projects、模型画像、角色表、workbench_ui 各自严格校验，见 §5–§7。
- fleet 子配置：`build_child_config` 剔除监听腿与 token 指针，`at_service=off`；带
  端口/监听请求的子配置在 preflight 被拒（`#155`）。

## 11. 兼容窗口（N-05）与 `display_tz` 迁移

### 11.1 `workbench_ui` 三个历史死键

`engine.json` 里的 `workbench_ui.session_days` / `max_failures` / `lockout_minutes`
当前仍接受但**不生效**（实际值只读 `config/workbench_ui.json`）。`doctor`、
`bootstrap check`（`legacy-ui-engine-keys` 行）与配置页逐项报
`legacy_ui_engine_key` WARN 并点名目标文件。迁移命令：

```bash
python -m super_agent.workbench_ui_legacy preview --root <root>
python -m super_agent.workbench_ui_legacy apply --root <root> --confirm
```

网页端用配置写操作 `legacy_ui_keys_migrate` 的 preview/apply（同一事务写 UI 文件并从
engine 移除三键；与 UI 已有值冲突时先展示 diff，需显式 `overwrite_ui=true`）。
**下一发布版本**会从引擎 `ALLOWED_KEYS` 删除这三键，残留键报专用
`legacy_ui_keys` 错误；升级前先完成迁移。删除/回滚语义与页面「不生效」标记由审计
测试覆盖。

### 11.2 代理配置的 `display_tz`

代理配置顶层 `display_tz` 是历史死键：接受但打 `display_tz_legacy` WARN，实际显示
时区在 engine 配置。`display_tz_update` 在同一事务里写实际 engine 文件并移除 agent
旧键，返回 `saved_value` / `effective_value` / `restart_required`（restart 类）。
CLI：

```bash
python -m super_agent.workbench_config_display --root <root> --set display_tz=UTC --confirm
```

## 12. 配置包（schema v3）CLI 与格式

配置包是**单个 JSON 文档**，只覆盖配置项（agent / engine / allowlist 及其 overlay /
项目登记 / 模型画像 / 角色配置 / `workbench_ui` / 规则 / 凭据），**不含运行态数据**。
整机数据迁移请用 §13 的完整迁移包（目录格式），两者不能混用。

### 12.1 结构与预算

- 顶层字段：`schema_version`（`3`）、`package_kind`（`config`）、`format_revision`
  （`1`）、`created_at`、`code_commit`、`include_sensitive`、`deletions`、
  `members`（权威清单）、`files`、`rules`、`auth`（仅敏感包）、`readme`。
- `members[]` 每项记录 `kind`、`source_binding`、`target_binding`、`sensitive`、
  `sha256`、`bytes`、`payload_key`。`kind` 允许：`agent`、`engine`、`allowlist`、
  `allowlist_overlay`、`gh_projects`、`model_profiles`、`roles`、`workbench_ui`、
  `rule`、`auth`。
- 绑定：根内用相对路径（`root://…`），根外用 `external:<kind>`（`engine`/
  `allowlist`/`overlay`/`gh_projects`/`model_profiles`/`roles`/`rules`/`auth`）。
  运行态目录（`data/`、`state/`、`sessions/`、`backups/`、`trash/`）与目录目标拒绝
  （`forbidden_member`）。
- 预算：整包 4 MiB、单成员 512 KiB、成员 500 个、单层规则 200 个、单规则 512 KiB；
  超限报 `package_budget_exceeded`。
- 普通包不含 `auth/` 与 `workbench_ui.password_hash`（UI 其他字段保留）；敏感内容
  只在显式 `--include-sensitive` 时出现，README 顶部带敏感横幅。

### 12.2 CLI

```bash
python -m super_agent.workbench_config_cli export --root <root> --out <package.json> \
  [--engine <engine.json>] [--include-sensitive]
python -m super_agent.workbench_config_cli preview --root <root> --package <package.json> \
  [--engine <engine.json>] [--remap <kind>=<path> ...] [--deletions <点路径> ...] [--include-sensitive] \
  [--allow-legacy-v2] [--confirm-credential-change] [--confirm-sensitive-overwrite] [--json]
python -m super_agent.workbench_config_cli apply --root <root> --package <package.json> \
  --plan-hash <plan_hash> --confirm [--engine <engine.json>] [--remap ...] [--deletions ...] [--json]
```

- `export`：写出包文件权限 `0600`（父目录 `0700`）；stdout 打印摘要（路径、成员数、
  敏感标记）。包内 `readme` 由 `workbench_config_io.README_BODY` /
  `workbench_config_package.README_BODY` 生成，列出真实命令与恢复后检查。
- `preview`：零写入；返回 `plan_hash` 与成员 diff/evidence。外部成员（`external:*`）
  必须带 `--remap KIND=PATH`（也接受 `--remap OLD=NEW`），否则 `unresolved_binding`。
  engine 的落点按 `--remap engine=PATH` → `--engine PATH` 指定的当前实际文件 →
  默认 `<root>/engine.json` 解析；源包是 `root://engine.json` 时也不会绕过外部目标。
  `plan_hash` 确定性、无时钟，绑定真实目标路径与原始 revision；相同输入两次结果一致。
- `apply`：必须带与 preview 一致的 `--plan-hash` 与 `--confirm`（缺 `--confirm` 直接
  非零退出）；包内容、选项、字段或目标文件 revision 任一变化 → `plan_hash_mismatch`，
  需重新预览。多文件写入同一事务提交，失败整批回滚。
- 确认旗标：敏感包 apply 需 `--include-sensitive`；旧版 v2 包需 `--allow-legacy-v2`；
  覆盖目标已有 `workbench_ui.password_hash` 需 `--confirm-sensitive-overwrite`；凭据
  指针变更需 `--confirm-credential-change`。输出中外部目标路径按安全标签脱敏。
- 旧版 schema v2 包：只允许既有白名单成员；未知/禁止/越界/运行态路径报
  `unknown_member`/`forbidden_member`；外部声明指向根外且 basename 有歧义报
  `legacy_external_ambiguous`；v2 只能预览，apply 需 `allow_legacy_v2`；其他版本号
  报 `unsupported_package_version`。
- 恢复后检查：`python -m super_agent.cli inspect --root <root>` 与
  `python -m super_agent.bootstrap check --root <root>`；需要重启项按 §9.3 重启。

## 13. 完整迁移与网页配置中心

完整迁移（`python -m super_agent.migration` 与页面 `/migration`）导出的是**目录包**，
包含运行态数据、规则、外部成员与可选凭据，流程、跨机步骤与 receipt 见
`docs/usage.md` §6。网页配置中心（`/config`、`/config/write`、
`/config/credentials`）的能力与路由如下。

### 13.1 页面与写操作

- `GET /config`：脱敏配置视图（只读）；`GET /config/write`：配置写操作页。能力注册表
  （来源、当前有效值、重启级别、待重启状态、只读项）与四端口表由同一注册表驱动。
- 每个写/导入/导出操作都有真实 `<form method="post">` 与提交按钮，无 JavaScript 即可
  完成 **preview → confirm → apply**；表单带隐藏 `csrf` 字段。
- `POST /config/write/<operation>/preview`：按字段类型解析表单（逗号列表→数组、
  布尔/整数/浮点转换、JSON 对象），返回规范化 plan、逐文件 diff、`plan_hash` 与签名
  `plan_token`；预览页只显示成员/差异/哈希/敏感掩码，不把上传正文或密钥放进隐藏字段。
- `POST /config/write/<operation>/apply`：需隐藏 `csrf`、`plan_token` 与
  `confirm=true`；校验 HMAC 与有效期，重读目标并重算计划；字段/operation/目标
  revision/包哈希不一致返回 `plan_stale`。项目凭据明文只在服务端内存从 preview
  暂存到 apply 一次性使用。
- 既有 JSON API `/api/config/<operation>/preview.json|apply.json` 与
  `X-SAFKC-WRITE` 保留；curl 调 API 返回成功只说明服务端动作完成，界面完成度以真实
  表单与 apply 后读回有效值为准。

### 13.2 上传、下载与路径边界

- `POST /config/import/upload`：`multipart/form-data` 上传（标准库解析），字段
  `kind=config|ledger|rules`、`file`。上传只做校验与暂存，与 preview 分离。
- 暂存目录由解析后的运行态根派生：`<state-dir>/config-import-staging/<16位hex>`，
  目录 `0700`、`payload.bin`/`meta.json` `0600`；state_dir 依次取 `--state-dir`
  （`store.root`）、agent `paths.engine_state_dir/state_dir`、engine `state_dir`，
  最后 `<root>/data`。
- 预算：multipart 段落/文件数/单文件 4 MiB/总包 4 MiB+64 KiB 先校验
  `Content-Length` 再累计正文；超限 413。上传后 preview 失败或 apply 结束立即清理；
  未引用且超过 24 小时的暂存项在下一次上传或服务启动时清理。
- 磁盘包只接受 import roots（默认 `<root>/backups` 与 `<root>/incoming`，
  `SAFKC_CONFIG_IMPORT_ROOTS` 可覆盖）内 resolve 后仍在根内的文件；拒绝任意绝对路径
  与 `..`，错误只给安全标签与原因。
- `POST /config/export/<config_export|ledger_export>`：返回附件下载，固定文件名
  `safkc-config-package.json`、`safkc-config-package-sensitive.json`、
  `safkc-ledger-export.jsonl`；敏感导出必须 POST＋CSRF＋`confirm=true`，GET 敏感导出
  返回 `post_required`。

### 13.3 项目登记、角色、模型与凭据写操作

- 可写操作覆盖：`engine_update`（`display_tz`、四端口与其它已验证运行配置）、项目
  增改删（`cwd`/`mode`/`creation_mode`/`issues`/`actions`/`roles`/`at_mode`/
  `rules_root`/`agent_runtime`/`source`/`credential` 指针，credential 变更需
  `confirm_credential_change=true`）、`gh_projects_update`（跨源 repo 冲突检查）、
  模型全局/项目覆盖/清除/worker rotation（项目级拒绝）、`ctx_gate_update`、
  `role_update`、导入导出与项目凭据。角色动作策略为代码只读。
- 凭据写入表单所在页面为 `/config/credentials`（独立受保护入口），不在普通表单里
  出现 token/密码输入框。

### 13.4 同根维护锁

- 运行态根下 `maintenance.lock` 记录 `job_id`/所有者 pid 与 cmdline hash/时间；配置
  preview/apply/import、凭据 set/clear、迁移恢复与迁移 apply 都检查该锁，占用时返回
  `maintenance_busy`。异常退出的残留锁按现有进程身份规则识别，不直接删除未知锁。
- 迁移准备：target 父目录必须存在、可写且在允许迁移目的地（`SAFKC_MIGRATION_DESTINATIONS`
  可扩展）内；空/不存在 target 在父目录使用 `.safkc-target-<规范化目标路径哈希>.lock`，
  不为放锁创建目标根；目标已有运行态时同时持路径锁与目标运行态维护锁。
- 网页 apply 在获取维护锁后再次校验 plan token/hash 与所有原始 revision，漂移即返回
  `plan_stale`。

## 14. 环境变量一览

| 变量 | 用途 |
|---|---|
| `SAFKC_WORKBENCH` | 工作台根：推导 `<root>/config/agent.json`、`<root>/allowlist.json`、`<root>/engine.json`、`<root>/data` |
| `SAFKC_AGENT_CONFIG` | 代理配置路径（已开 shell 可能仍指旧根，显式传） |
| `SAFKC_ALLOWLIST` / `SAFKC_ENGINE` | 策略表 / 引擎配置覆盖 |
| `SAFKC_ROLES_FILE` | 角色表路径（优先于 `<检出目录>/config/roles.local.json`） |
| `SAFKC_MIGRATION_DESTINATIONS` | 允许的迁移目的地扩展 |
| `SAFKC_CONFIG_IMPORT_ROOTS` | 允许的磁盘配置包目录覆盖 |
| `SAFKC_REPO` | 引擎检出覆盖（启动脚本注入） |
| `GITHUB_TOKEN` | 引擎回路认的 token（私有仓匿名读=404） |
| `PYTHONPATH=<engine checkout>` | 子进程从项目 cwd 解析 `super_agent` |
| `WSS_BUS_PORT` | 总线端口覆盖（默认 58800） |
| `KIMI_CODE_HOME` | 控制台服务端主目录 |
| `SAFKC_ROOT` | `rules_selfcheck` 类工具的引擎根覆盖 |
| §2.2 表中的变量 | 对应 `agent.json` 键的覆盖 |

## 15. 配置怎么错算错

- 引擎配置未知段/键、类型错、越界端口、非 loopback host、坏时区 → `ConfigError`
  / 校验拒绝，拒起。
- 代理配置未知键、损坏、`schema_version` 非 `1` → 做任何事之前失败并打印路径，
  rc=2；`display_tz` 旧键给 WARN。
- 策略表非法/overlay 越权 → 拒绝或回退上一份好副本（§9.1）。
- `ctx_gate.thresholds` 非法值 → WARN 一行并整节回退默认（`docs/ctx_gate.md`）。
- fleet 子配置带监听腿/端口请求 → preflight 拒绝清单命中，拒起。
- 旧 N-05 三键 → 当前 WARN 并在页面标「不生效」，下一版本拒绝（§11.1）。
