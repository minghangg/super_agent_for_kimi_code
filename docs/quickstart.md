# 最小 allowlist → 网页第一次配置

本页回答两件事：**新人第一份 `allowlist.json` 最少写几个字段**，以及**第一次配置怎么从
网页一次完成**（项目、overlay、项目登记、凭据、模型、迁移入口）。
启动步骤（`init` → 设 `SAFKC_WORKBENCH` → `start_launcher`）与 `bootstrap check/run`
见 `README.md` 的「三步启动」「打开页面完成第一次配置」。

全量字段与校验见 `docs/config.md` §5，样例见 `config/sample.allowlist.json`。

## 1. 一份能跑的最小表

```json
{
  "schema_version": 1,
  "projects": {
    "my-project": {
      "repo": "yourname/yourrepo",
      "cwd": "D:/my-project"
    }
  }
}
```

**只有这四个键是非给不可的**（其中 `schema_version` 与 `projects` 在顶层）：

| 键 | 必填原因 | 不合法时 `doctor` 怎么说 |
|---|---|---|
| `schema_version` | 必须是 `1`；别的值说明这份文件是另一套规则写的 | `schema_version must be 1`，`[FAIL] config-bad` |
| `projects` | 必须是对象；空对象 `{}` 合法，含义是「允许零个项目」 | `projects must be an object` |
| `<项目名>.repo` | 必须是 `owner/name` 形状，引擎靠它认领仓库 | `project 'x': repo must be 'owner/name'` |
| `<项目名>.cwd` | 必须是非空字符串；按它启动的会话在这里跑 | `project 'x': cwd must be a non-empty path string` |

其余字段都有默认值，**不写就是默认**：

| 键 | 默认值 | 含义 |
|---|---|---|
| `mode` | `observe` | 不执行任何外部动作，`external_actions` 恒为 0 |
| `creation_mode` | `pm_created` | 只接受这一个值；没有获批路径时引擎不自己建会话 |
| `issues` | `[]` | 写入门：Issue 号必须在表内才可写，**空表＝全拒**。引擎每轮把数据源返回的开放且未挂起单号同步进 overlay（`allowlist.local.json`）；tracked 里的 `issues` 只是初始快照 |
| `actions` | `["collect", "reconcile"]` | 只读动作。`send`／`assign`／`bind`／`close` 等写入动作要显式加；`create_worker`/`create_qa` 在 `creation_mode` 下始终被拒 |
| `roles` | `["worker", "qa"]` | 允许在本项目里出现的会话角色 |
| `at_mode` | `false` | 走 AT 需求模式（`docs/at_mode.md`）。试点项目才置 `true` |

其它可写项目字段：`rules_root`（字符串或 `{path, anchor}`，anchor 为 `cwd`/`workbench`）、
`source`（provider 名或 `{provider, options}`）、`credential`（指针）、`model_profile`、
`agent_runtime`、`credentials.git`、`max_active_writers`。未知项目字段拒绝。
完整列表与 `overlay` 规则见 `docs/config.md` §5。

上面写的 `cwd` 是绝对路径，不是笔误：它要指向**真实存在的目录**，且不要用相对值。
`doctor` 只校验它是非空字符串，不查目录在不在；`once`／`run` 启动前的 preflight 才会
打一条 WARN：

```text
WARN 项目 'my-project' 的 cwd 不存在：D:/definitely/not/here（本引擎不读它，但按它启动的会话会失败）
```

它是 WARN 而不是 fatal——本轮的调度不读这个值，但按它启动的会话会失败。相对值的基准
是进程的当前目录，换一个终端跑就换一个意思，所以别用相对值（`README.md` 步骤 4 示例里
的 `"."` 只在这个前提下才安全）。

## 2. 第一次配置：直接走网页

启动后从 `<根>/data/workbench_ui.url` 打开页面；设过密码先 `/login`。写操作全部是
真实 `<form method="post">`，无 JavaScript 也能走 preview → confirm → apply：

| 要配什么 | 在哪里配 | 落盘位置 |
|---|---|---|
| 新增/修改项目 | `/config/write` 的项目表单（`project_add`/`project_update`/`project_remove`） | `allowlist.json` |
| 真实仓库名、单号、动作、模式 | 同页表单，或手工写 overlay | `<根>/allowlist.local.json` |
| 项目名→仓库登记 | `/config/write` 的 `gh_projects_update` | `<根>/config/gh_projects.json`（或 `github.projects_file`） |
| 项目 GitHub 凭据 | `/config/credentials`（`project_credential_set`/`clear`） | `<根>/auth/projects/<项目>.env` |
| 模型画像与 worker rotation | `/config/write`（`model_update`/`model_rotation_update`/`model_project_clear`） | `model_profiles.json` |
| 端口、`display_tz` 等引擎项 | `/config/write` 的 `engine_update` | `engine.json`（restart，按提示重启） |
| 角色、阈值、规则导入导出 | `/config/write` 对应操作 | 角色表 / `agent.json` / 规则目录 |

写页面上的能力表给出每个操作的重启级别（立即生效／需重启／下次调度生效／只读），
预览显示逐文件 diff 与 `plan_hash`，确认后提交；字段或目标 revision 变化会要求重新预览。

### 2.1 本地覆盖（overlay）与项目登记（`gh_projects.json`）

- **overlay**：同目录 `<stem>.local.json`（即 `allowlist.local.json`），只允许覆盖项目的
  `repo`、`issues`、`actions`、`mode`、`roles`、`at_mode` 与 `defaults.mode`；其余键继承
  tracked 文件，不能引入 tracked 未定义的项目。合并后再次完整校验；overlay 损坏时报告
  并回退只用 tracked。删除 overlay 恢复单文件行为。真实仓库名与私有单号放这里，不放进
  被跟踪的 tracked 文件。
- **`gh_projects.json`**：`{"schema_version": 1, "projects": {"<项目键>": "owner/repo"}}`；
  顶层只允许这两个键。同一项目键在 `gh_projects` 与 allowlist 的 `repo` 不一致（大小写
  不敏感）会被跨源冲突检查拒绝（`gh_projects_update`）。

### 2.2 凭据

- 优先在 `/config/credentials` 按项目写入：只写不读回，预览只显示项目、目标路径与掩码；
  文件 `0600`、目录 `0700`。目录解析顺序：`github.project_credentials_dir` →
  `github.token_file` 绝对路径的父目录下 `projects/` → `<根>/auth/projects`。
- 全局凭据在 `<根>/auth/github.env`；token 需要什么 scope 见 `docs/auth.md`。凭据是
  指针，不要写进 tracked 文件或 allowlist 的 `credential`/`credentials.git`（后者只收
  指针/引用，不接受密钥正文）。

### 2.3 模型画像表

- 路径：`engine.model_profiles_path` → `models.profiles_file` →
  `<根>/config/model_profiles.json`。
- `schema_version` 1 或 2；`rotation` 非空列表 `{model, effort}`；`profiles.<role>`
  `{model, effort[, thinking]}`；schema 2 可写 `projects.<项目>.profiles.<角色>`。项目级
  `rotation` 与 `profiles.worker` 死键被拒（worker 只来自 rotation）。

### 2.4 第一次完整链路

1. 跑只读预检：`python -m super_agent.bootstrap check --root <根目录>`（逐项报告解释器、
   包、工作台根、agent 配置、旧 UI 键、规则、session root、运行态根、模型、凭据、项目、
   白名单；rc `0` 全过／`1` 有缺项／`2` 没跑成）。
2. 缺项按 `fix` 行补齐（`/config/write`、`/config/credentials` 或对应文件）。
3. 真实一次链路：`python -m super_agent.bootstrap run --confirm --repo owner/name --root <根目录>`
   （必须 `--confirm` 且必填 `--repo`；会创建测试 Issue）。
4. 整机迁移与配置包导出见 `docs/usage.md` §6；网页入口 `/migration` 与
   `/config/write` 的导出操作。

完整主线：安装/`init` → 启动 → 打开页面 → `bootstrap check` → 新增项目/登记
`gh_projects`/凭据/模型 → 预览确认配置 → 配置包导出或源机完整导出 → 可信传包 →
目标机恢复与检查。

## 3. 写完怎么验

```bash
python -m super_agent.cli doctor
```

看 `config` 那一行：

```text
[OK  ] ok  config  allowlist ok projects=['my-project'] allowlist=tracked generation=1
```

- `projects=[...]` 与你写的一致 ⇒ 加载成功；
- `projects=[]` ⇒ 文件是空的，合法但什么都不放行；
- `[FAIL] config-bad: allowlist …` ⇒ 校验失败，冒号后那句就是上表某个键的报错原文。
  `doctor` 只报这一行，**不看有没有旧副本**；`once`／`run` 的行为见下文「改了文件不必
  重启」。

`allowlist=` 后面是**实际读的那份文件**。设了 `SAFKC_WORKBENCH` 时默认就是
`<根>/allowlist.json`（`init` 已在根下建好空文件）；`SAFKC_ALLOWLIST` 可显式覆盖。

也可以在 `<根>/config/agent.json` 里写绝对路径：

```json
{"github": {"allowlist_file": "D:/my_workbench/allowlist.json"}}
```

`github.allowlist_file` 的声明值在引擎加载器里**原样使用**：相对路径按进程当前目录解释，
换终端就换含义（实测写 `"allowlist.json"` 会让 `doctor` 报
`config-bad: cannot read allowlist allowlist.json; nothing is allowed`）；工作台写操作则把
相对路径按根锚定。所以统一写绝对路径。`init` 写的 `config/agent.json` 是
`{"schema_version":1,"paths":{"state_dir":"data"},"agent":{"session_root":"sessions"}}`；
它在根存在时被默认推导读取，根下 `allowlist.json` 不填项目则是合法空表
（`projects=[]`，允许零个项目）。`config/agent.json` 与 `engine.json` 都是严格校验：
未知键、类型错、越界端口拒绝并报完整点路径（合法键见 `docs/config.md` §3/§4）。

## 4. 改了文件不必重启（仅 allowlist）

引擎**每轮开始前**调一次 `poll()` 做热重载（触发条件是 mtime＋大小＋内容哈希，不是只看
mtime），新内容先完整校验再替换。校验不过时分两种情况，**区别只在「之前有没有成功加载
过一次」**：

- **有**上一份好副本（引擎写在 `<state_dir>/allowlist.last-good`）⇒ 继续用那一份，下一轮
  开头打 WARN，rc=0：

  ```text
  WARN allowlist 仍是上一份可用副本（allowlist allowlist.json: schema_version must be 1）：改好的文件没有被接受
  ```

- **没有**（第一次就写坏）⇒ 直接拒绝启动，rc=2，什么都不跑：

  ```text
  config refused: allowlist … 不可用：allowlist allowlist.json: schema_version must be 1（没有任何项目被允许）
    fix the allowlist (or pass --allowlist <file>), then run again.
  ```

重载只影响之后的事件，不影响正在跑的那一轮。`doctor` 在两种情况下都报 `[FAIL] config-bad`
（它只看文件，不看有没有旧副本）。`engine.json`、`config/agent.json` 的改动需重启引擎；
网页写操作按各自的重启级别提示（`docs/config.md` §9）。

## 5. 反例：验证拒绝不要用错单号

想在 allowlist 里写个错单号来验证「拒绝生效」是白试——`issues` 每轮会被改写成数据源
返回的真实单号（`engine.py` 的 `_sync_allowlist_issues`），错单号很快就不存在。

稳定可复现的拒绝是**项目名与仓库对不上**：把 `repo` 写成你没有的仓库，或删掉整个项目，
然后在 `<state_dir>/events.jsonl` 里找这一行：

```json
{"type": "dispatch.refused", "reason": "no project claims this repository (repository not allowlisted)", "issue": <单号>}
```

白名单拒绝不写进标准输出，`once`／`run` 只打它们那一行 summary——所以
`external_actions=0` 且 `rc=0` 说明不了是没活干还是被拒了。

（`events.jsonl` 在 `<state_dir>` 下；没定工作台根时是本仓的 `data/events.jsonl`。）
