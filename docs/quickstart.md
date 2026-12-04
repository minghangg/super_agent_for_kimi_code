# 最小 allowlist：让第一张单能被调度

本页只回答一件事：**新人第一份 `allowlist.json` 最少要写几个字段，写完怎么验。**

全量字段说明见 `config/sample.allowlist.json`（带 `_comment`）；调度语义见 `README.md` 的七步第 4 步。这里不重复。启动本身的步骤见 README 的「三步启动」。

## 一份能跑的最小表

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
| `issues` | `[]` | 放行的单号；每轮会被改写成数据源返回的真实单号 |
| `actions` | `["collect", "reconcile"]` | 只读动作。`send`／`assign`／`close` 等写入动作要显式加 |
| `roles` | `["worker", "qa"]` | 允许在本项目里出现的会话角色 |
| `at_mode` | `false` | 走 AT 需求模式（`docs/at_mode.md`）。试点项目才置 `true` |

上面写的 `cwd` 是绝对路径，不是笔误：它要指向**真实存在的目录**，且不要用相对值。`doctor` 只校验它是非空字符串，不查目录在不在；`once`／`run` 启动前的 preflight 才会打一条 WARN：

```text
WARN 项目 'my-project' 的 cwd 不存在：D:/definitely/not/here（本引擎不读它，但按它启动的会话会失败）
```

它是 WARN 而不是 fatal——本轮的调度不读这个值，但按它启动的会话会失败。相对值的基准是进程的当前目录，换一个终端跑就换一个意思，所以别用相对值（`README.md` 的九字段示例里的 `"."` 只在这个前提下才安全）。

## 写完怎么验

```bash
python -m super_agent.cli doctor
```

看 `config` 那一行：

```text
[OK  ] ok  config  allowlist ok projects=['my-project'] allowlist=tracked generation=1
```

- `projects=[...]` 与你写的一致 ⇒ 加载成功；
- `projects=[]` ⇒ 文件是空的，合法但什么都不放行；
- `[FAIL] config-bad: allowlist …` ⇒ 校验失败，冒号后那句就是上表某个键的报错原文。`doctor` 只报这一行，**不看有没有旧副本**；`once`／`run` 的行为见下文「改了文件不必重启」。

`allowlist=` 后面是**实际读的那份文件**。出厂时它是本仓的 `config/allowlist.json`；想让白名单跟着工作台根走，**首选设环境变量**（`init` 会把这三行原样打出来，可迁移、不写死机器路径）：

```bash
export SAFKC_ALLOWLIST=<根>/allowlist.json
```

也可以在 `<根>/config/agent.json` 里写绝对路径：

```json
{"github": {"allowlist_file": "D:/my_workbench/allowlist.json"}}
```

相对路径在这里不安全：按进程当前目录解释，实测写成 `"allowlist.json"` 会让 `doctor` 报 `config-bad: cannot read allowlist allowlist.json; nothing is allowed`。`init` 已经在 `<根>/` 下建了一份空的 `allowlist.json`，**不设变量也不写这个键，它就不生效**：`init` 写的 `config/agent.json` 只有 `{"schema_version":1,"paths":{"state_dir":"data"}}`，引擎照旧读本仓那份。实测：填好 `<根>/allowlist.json` 后 `doctor` 仍打 `allowlist ok projects=[]`，`allowlist=` 指向本仓那份——文件填了，指针没接上。

改了文件不必重启：引擎**每轮开始前**调一次 `poll()` 做热重载（触发条件是 mtime＋大小＋内容哈希，不是只看 mtime），新内容先完整校验再替换。校验不过时分两种情况，**区别只在「之前有没有成功加载过一次」**：

- **有**上一份好副本（引擎写在 `<state_dir>/allowlist.last-good`）⇒ 继续用那一份，下一轮开头打 WARN，rc=0：

  ```text
  WARN allowlist 仍是上一份可用副本（allowlist allowlist.json: schema_version must be 1）：改好的文件没有被接受
  ```

- **没有**（第一次就写坏）⇒ 直接拒绝启动，rc=2，什么都不跑：

  ```text
  config refused: allowlist … 不可用：allowlist allowlist.json: schema_version must be 1（没有任何项目被允许）
    fix the allowlist (or pass --allowlist <file>), then run again.
  ```

重载只影响之后的事件，不影响正在跑的那一轮。`doctor` 在两种情况下都报 `[FAIL] config-bad`（它只看文件，不看有没有旧副本）。

## 反例：验证拒绝不要用错单号

想在 allowlist 里写个错单号来验证「拒绝生效」是白试——`issues` 每轮会被改写成数据源返回的真实单号（`engine.py` 的 `_sync_allowlist_issues`），错的很快就不存在。

稳定可复现的拒绝是**项目名与仓库对不上**：把 `repo` 写成你没有的仓库，或删掉整个项目，然后在 `<state_dir>/events.jsonl` 里找这一行：

```json
{"type": "dispatch.refused", "reason": "no project claims this repository (repository not allowlisted)", "issue": <单号>}
```

白名单拒绝不写进标准输出，`once`／`run` 只打它们那一行 summary——所以 `external_actions=0` 且 `rc=0` 说明不了是没活干还是被拒了。

（`events.jsonl` 在 `<state_dir>` 下；没定工作台根时是本仓的 `data/events.jsonl`。）
