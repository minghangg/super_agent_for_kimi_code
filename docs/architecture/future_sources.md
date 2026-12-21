# 未来 Source 附录：再接一个 Issue 真源要满足什么（仅设计，不实现）

> **状态：未实施，不验收。** 本仓没有 Obsidian 适配器、没有 registry entry、没有示例生产配置。
> 本文只写清「未来启用前必须先回答的问题」，避免下一个人把附录当 roadmap 直接开工。
> 启用前由用户另行批准需求、格式与验收；**不根据本附录自动开发**。

## 一、为什么现在不写

GitHub 是当前唯一真源，`datasources/registry.py` 里只有 `github` 与 `fixture` 两项。
第二源现在做，代价是 90% 的复杂度花在「还没有真实需求」的分支上：分页、写回、对账、
身份映射各要一套，而每一套都会与 GitHub 那一套产生第二真源的风险。
先做的是**让协议足够宽**，不是先写实现。

## 二、五条前置条件（缺一条就不许开工）

### 1. 外部稳定 id 的三元映射

必须同时存在并互相可逆：

| 形状 | 例子 | 谁产生 |
|---|---|---|
| 外部稳定 UUID | vault 笔记的持久 id | 远端（不是路径，不是文件名） |
| 人可读键 | `owner/repo#N` | 本项目 `issuekey.thread_key()` |
| 远端数值 id | 评论／单的整数 id | 远端 API |

三条硬规矩：

- **线程键仍是 `owner/repo#N`，provider 并列携带而不进键**（`IssueRef.provider`）。
  把 provider 拼进键，切源那一刻所有游标一起归零——这是已经踩过的坑。
- **映射必须持久且可重建**：存映射不是第二真源，删掉能从两端重建。
- 路径、文件名、标题**不得**当身份：改个名就换了一张单。

### 2. 分页完整性声明

`PageResult`／`IssueListing` 的两种声明必须由**一次翻页自己给出**，不能从返回行数去猜：

- `contiguous`：cursor 以上没有洞（够一轮增量消费）；
- `pagination_complete`：真的翻到底了（够重建投影）。

翻不到末页时必须 `pagination_complete=False` 并写明 `stop_reason`，
调用方据此挂起而不是「第一页当全量」。

### 3. 写侧独立实现，且失败必须响亮

评论、关单、打标签各是什么操作要逐条写清。**不允许**读侧能跑就宣称「源可用」：
历史教训是写侧返回 `{}` 让调用方打印「commented … id=None」，记了一条根本没发出去的台账。
传输失败（`_status == 0` 那种形状）必须抛，不许返回空 dict。

### 4. 单一时点单一权威源

- 某项目某时刻**只有一个**权威 Issue 真源，由 `ProjectSpec.source_provider` 点名。
- **不做持续双向同步**。真源切换是一次迁移动作：旧源写一次冻结标记，新源接管游标。
- 切换后旧源的游标不得被继续消费；`provider` 并列携带正是为了让这件事可判定。

### 5. 远端内容不进迁移包

`DeploymentPackage` 只保存**位置、访问方式和必要身份**，不复制远端正文：

- 存：vault 路径或 API base、凭据指针（不是值）、项目→源映射；
- 不存：笔记正文、评论全文、附件；
- 理由：内容复制进包就是第二真源，恢复后两边各改一半无法对账。

## 三、协议已经具备的形状（现在就是对的）

| 需要的能力 | 现在由谁提供 | 够用吗 |
|---|---|---|
| 六方法齐全才算源 | `datasources.check_source()` | 够：一缺就报名字 |
| 完整性声明 | `PageResult`／`IssueListing` | 够：裸 list 被 `as_page_result()` 拒绝 |
| 能力声明 | `IssueWriter.capabilities` | 够：未声明即 `UnsupportedCapability` |
| 唯一决策点 | `datasources/registry.py` | 够：Engine／CLI 不再长 `if source ==` |
| 身份不进 provider | `issuekey.thread_key()` | 够：`provider` 只是并列字段 |
| 缓存按项目隔离 | `registry.project_reader()` | 够：两个项目不共享一份 `github_cache` |

**这些形状不需要为 Obsidian 预埋任何类。** 加新源时是一个 registry entry ＋ 一个适配器文件，
Engine／FleetController 零业务分支。

## 四、会被退回的写法

| 写法 | 为什么不行 |
|---|---|
| 先写 `ObsidianSource` 骨架，方法体 `return []` | 「这家没有单」与「读不出来」混成一个答案 |
| 为未来源预留 `if provider == "obsidian"` 分支 | 决策点被拆散，源越多分支越多 |
| 把笔记路径当线程键 | 改名即换单，游标、去重、归档全部失效 |
| 读侧通了就宣布「已支持」 | 写侧没实现＝页面显示成功、远端什么都没发生 |
| 把 vault 正文打进 DeploymentPackage | 迁移包变成第二真源，恢复后无法对账 |
| 在 `issue_cli.py` 里加源分支 | 策略模块长出传输分支，两类职责混在一起 |

## 五、将来真的要做时的入口

1. 先按第二节五条逐条写答案，写不出就退回问「这里的单到底是什么」。
2. 实现六方法 + 一个 writer，跑 `check_source()` 与 `write_client` 的失败路径测试。
3. 在 `datasources/registry.py` 加一个 entry；**不加**在 `issue_cli`／`engine` 里。
4. 用两个项目（一 GitHub 一未来源）跑一次隔离验收：游标、缓存、凭据互不覆盖。
5. 由用户批准后，才把该源从「附录」移进 `docs/architecture/datasources.md` 的现状表。

## 六、当前验收（本附录自己的判据）

- 代码里**没有** `obsidian` 的 registry entry、适配器或示例生产配置。
- `registry.build_reader("obsidian")` 抛 `UnsupportedCapability`，测试钉死。
- 迁移包里**没有** Obsidian 内容或 vault 路径。
- 本文只描述前置条件与反例，不含任何「已支持」的声明。
