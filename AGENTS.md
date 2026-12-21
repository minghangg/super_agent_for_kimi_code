# AGENTS.md（本仓 · 开源底座）

> 本文件只回答四件事：这仓是什么、Issue 在哪、运行态放哪、规则从哪来。**越薄越好**；
> 章程基线与 shared 随仓分发，工作台的私有补充不往这里复制（详见第 4 节）。
> 本文件只写自动化检查抓不住的内容——检查本身见 CI（全量 pytest × 双平台 +
> privacy_gate 两个形态，含提交作者与 origin 私账号扫描）。

## 0. 目标（先读这个，冲突时按它取舍）

把 safkc 从「引擎＋命令行」推进为**以工作台 UI 为主操作面的多项目 agent 工作台**：
用户在页面上看全局与项目状态、改全部配置并一键迁移机器、设常驻密码、配全局与
项目×角色的模型、按项目隔离 GitHub 凭据、直接回答 AT 调研问卷。

取舍规则：

1. 既有惯例与本目标冲突时，**以目标为准做适度调整**，在交付评论写明「改了什么旧
   惯例、为什么符合目标」。
2. worker 可在目标方向内做适度裁定（命名、布局、组件归并、小结构），不必事事上
   升；**越界仍须停**——新依赖、新写路径、安全红线（密钥不落盘不回显、
   privacy_gate、单 runner 锁）、删他人功能。
3. 目标不豁免质量门：判据、L3、行数纪律照常（机制在 CI 与 size_baseline，不靠本文件）。

## 1. 本仓是什么

`super_agent_for_kimi_code` 是**开源底座**：确定性任务引擎（事件采集、Assignment
状态机、outbox、关单对账）＋设计文稿。它不含任何私有项目、私有身份、会话编号与
凭据；配套的私有工作台是另一个仓，两者不是同一件事。

## 2. Issue 真源＝GitHub（单一真源）

- 过程与结论的唯一真源是本仓 `origin` 指向的那张仓的 issue 列表；任何本地文件都
  不是第二真源。
- 本地 `state/index.json`（评论游标、seen 计数）**是可重建缓存**：删掉重跑即重建，
  丢它不丢事实。看到本地索引与 Issue 不一致时，以 Issue 为准。
- 单号只在本仓内解释；跨仓引用写全 `owner/repo#N`（`issuekey.py` 的线程键就是
  `owner/repo#N`，数字键只为旧数据留只读兼容）。

## 3. 运行态放哪（与 #52 三层骨架对齐）

`#52` 定 `auth/` `rules/` `data/` 三层：**`data/` 是运行态、`rules/` 是规则生效位**。

- 运行态默认落 `data/`（旧根 `state/` 由 `choose_root()` 显式声明后只读回退）。
  `Store` 启动时跑 `check_migration()`：`.migrating` 标记在或关键 JSON 解析失败即
  拒启——拒绝猜测路径。
- `auth/` **不入库、不在克隆里预置**（`.gitignore` 整目录忽略）：只放指针不放值，
  一旦被跟踪，`privacy_gate` 判 `runtime path tracked` 并 rc=1。说明在 `docs/auth.md`。
- `rules/candidates/**` 是**备选池**不是生效位；生效位只有 `rules/charters/` 与
  `rules/shared/`（warmup 直接读这两处）。
- 根目录散落的运行文件（`monitor.log`/`sessions.json` 等）＝**配置未注入的回退产
  物**：不入库、不登记为产物。这是已知取舍（`state_root()` 未注入时回落 cwd），
  修它属于引擎逻辑改动，不在维护单顺手做。

## 4. 规则从哪来

| 目录 | 是什么 | 谁维护 |
|---|---|---|
| `rules/charters/` | **章程基线**：每个角色的通用职责与会话契约（#95 起有意迁入） | 本仓随码维护 |
| `rules/shared/` | **随仓分发**的共用规则与技能（`code_style`/`fail_loud`/`worker_conduct` 等） | 同上 |
| `rules/candidates/` | **备选池**：只作维护者参考，不生效、不加载 | 备选 |
| `rules/templates/` | 新项目/工作台建层的起手模板 | 本仓 |

- **只分发基线，不分发私有补充**：工作台自己的项目规则、协作手册、成员与机器台账
  留在工作台仓。两者不矛盾——基线随码，补充私有。
- 工作台的 `rules/shared/**` 通过绝对路径注入，**路径不进本仓**；引用只写规则名。
- **改界（用户 2026-12-14 定）**：工作台侧（supervisor/PM）只改工作台的私有补充与
  各项目规则；本仓的全局规则与本文件**不由工作台侧修改**——要改在本仓开 issue 提案，
  由维护者落。**维护者**改基线时同步考虑工作台的补充是否需要跟随。
- 在本仓新增约定时写进本节，**不新开文件**。

### 4.1 `backup/` 是什么

`backup/` 是**改前快照**（按日期副本），只作本地回滚点：`.gitignore` 忽略
`backup/rules/`，`git ls-files backup/` 必须为空（privacy_gate 与入库测试都盯着）。
它可删可重建；需要「改前文本」的单据由 Issue 里的 commit 坐标回答。想长期留档，
放进**自己的工作台仓**，本仓不接管。

## 5. 隐私门禁

```bash
python tools/privacy_gate.py            # 合并前必跑，rc≠0 即 P0
python tools/privacy_gate.py --refs all # 额外扫全部 ref
```

## 6. 已知取舍（不要在维护单里"顺手修"）

- `config/allowlist.json` 里的 `repo` 是**公开占位名**，真实仓名走未跟踪的
  `config/allowlist.local.json`——改占位名不会让引擎指向真实仓。
- 模块尺寸纪律的执行者是 `tools/size_baseline.py`＋`tests/test_module_size.py`
  （两条表只降不升）；架构图由 `tools/architecture_map.py` 生成、
  `tests/test_p4_6_architecture_map.py` 钉住时效。想改文档先改这两个机制。
