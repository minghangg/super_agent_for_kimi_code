# AGENTS.md（本仓 · 开源底座）

> 本文件只回答四件事：这仓是什么、Issue 在哪、运行态放哪、规则从哪来。**越薄越好**；**章程基线与 shared 随仓分发，工作台的私有补充不往这里复制**（详见第 4 节）。

## 1. 本仓是什么

`super_agent_for_kimi_code` 是**开源底座**：确定性任务引擎（事件采集、Assignment 状态机、outbox、关单对账）＋ 设计文稿。
它不含任何私有项目、私有身份、会话编号与凭据。配套的私有工作台是另一个仓，两者不是同一件事。

## 2. Issue 真源＝GitHub（单一真源）

- **过程与结论的唯一真源是 GitHub Issue**，即本仓 `origin` 指向的那张仓的 issue 列表。任何本地文件都不是第二真源。
- 本地 `state/index.json`（评论游标、seen 计数）**是可重建缓存**，不是台账：删掉重跑即可重建，丢它不丢事实。
- 因此：**看到本地索引与 Issue 不一致时，以 Issue 为准**；索引里出现别的仓的单号，说明它被旧工作台数据污染过，重建即修正。
- 单号只在本仓内解释。跨仓引用必须写全 `owner/repo#N`，不要用裸数字（`issuekey.py` 的线程键就是 `owner/repo#N`，数字键只为旧数据留只读兼容）。

## 3. 运行态放哪（与 #52 的三层骨架对齐）

`#52` 定的是 `auth/` `rules/` `data/` 三层：**`data/` 是运行态、`rules/` 是规则生效位**。三层均已落地：

- 运行态落在 `data/`（新根，默认）与 `state/`（旧根，迁移期并存，两者都已被 `.gitignore` 忽略）。`Store` 构造时先跑 `store.check_migration()`：`.migrating` 标记在、或 6 个关键 JSON 之一解析失败，即拒绝启动。选根由 `cli._build()` 调 `store.choose_root()`：`data/` 里有任何引擎文件就用它；旧根**必须显式声明**（`legacy_state_dir`），没声明就只读所选根。**旧根不再按目录名反推**（#140）：`root.parent / "state"` 在根改成 `data/` 之后恒指向不存在的目录，静默返回空比报错更危险。
- `auth/` **不入 git、不在克隆里预置**：`.gitignore` 整目录忽略，连占位文件也不跟踪，`git clone` 之后没有这个目录。需要放指针时自己 `mkdir -p auth` 再写文件；它一旦有文件被跟踪，门禁就判 `runtime path tracked (prefix auth/)` 并 rc=1。只放指针，不放值。说明在 `docs/auth.md`。
- `rules/candidates/**` 是备选池（14 份脱敏件＋`INDEX.md`），`rules/active/` 是生效位，由 `python -m super_agent.rules_init` 选择落位。迁移到 `data/` 时**只改目录名，不改语义**：运行态仍然「可删、可重建、永不入库」。
- 根目录出现的散落运行文件一律视为**配置未注入的回退产物**（见第 5 节），不入库、不登记为产物。

## 4. 规则从哪来

`rules/` 下有三层，各自来源不同，别按「这里有没有规则文件」判断合法性——判断依据是下面这张表：

| 目录 | 是什么 | 从哪来 | 谁维护 |
|---|---|---|---|
| `rules/charters/` | **章程基线**：每个角色的通用职责与会话契约 | #95（commit `91ff042`）起**有意迁入**，不是漏拷 | 本仓随码维护 |
| `rules/shared/` | **随仓分发**的共用规则与技能（`code_style`／`fail_loud`／`worker_conduct`／`delivery_check` 等） | 同上，改写后入仓 | 本仓随码维护 |
| `rules/candidates/` | **备选池**：14 份脱敏件＋`INDEX.md`，由 `python -m super_agent.rules_init` 挑进 `rules/active/` | 按 `INDEX.md` 的 13 条脱敏规则改写后入池 | 备选，未生效 |

- **只分发基线，不分发私有补充**：工作台自己的项目规则、协作手册、成员与机器台账**仍留在工作台仓**，不镜像进本仓。所以「本仓有章程」与「本仓不复制工作台实体」并不矛盾——前者是基线，后者是那份私有补充。
- 私有工作台的 `rules/shared/**` 通过绝对路径注入，**路径不进本仓**；需要引用时只写「规则名」。
- 需要在本仓新增约定时，写进本节，**不新开文件**。

### 4.1 `backup/` 是什么、归谁

`backup/` 是**改前快照**（规则与模块的按日期副本），只作本地回滚点，**不是产物、不进公开仓**：

- `.gitignore` 已忽略 `backup/rules/`；`git ls-files backup/` 必须为空（#167 项 3 把历史误入库的 55 个文件撤出跟踪，本地内容保留）。
- 它**可删可重建**，没有它不影响任何运行路径；需要引用「改前文本」的单据由 Issue 里的 commit 坐标回答，不靠这份副本。
- 维护者想长期留档，就放进**自己的工作台仓**，本仓不接管这个职责。

## 5. 已知取舍（不要在维护单里"顺手修"）

- `state_root()` 未注入时回落到 `Path()`（即当前目录），于是 `monitor.log`／`sessions.json` 会落在 cwd。这是**缺省值悄悄变成一种语义**的隐患，已登记待办；修它属于引擎逻辑改动，不在纯维护单范围内。
- `config/allowlist.json` 里的 `repo` 是**公开占位名**，真实仓名走未跟踪的 `config/allowlist.local.json`。改占位名不会让引擎指向真实仓，改 overlay 才会。

## 6. 隐私门禁

```bash
python tools/privacy_gate.py            # 合并前必跑，rc≠0 即 P0
python tools/privacy_gate.py --refs all # 额外扫全部 ref
```

提交作者必须是 `safkc-bot <safkc-bot@users.noreply.github.com>`；用 `-c user.name=...` 覆盖成个人身份会让 `--refs all` 变红，且公开仓无法回收。
