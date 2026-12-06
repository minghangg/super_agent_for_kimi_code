# 数据源层：Issue 从哪来、评论往哪去

**现在是什么／边界在哪／加新的怎么加。**

## 一、现在是什么

只有 GitHub 一个源，但**已经被切成三块，各自职责清楚**。这一点比 Issue 正文里写的「`issue_*` 一族直接绑定 GitHub」更细，写文档必须写准现状。

| 块 | 模块 | 职责 | HTTP 出口 |
|---|---|---|---|
| **读**（引擎侧） | `super_agent/github/` | 列单、读评论、翻页、`flow`、`title`、`issue_state` | `github/client.py`（仅 GET） |
| **写**（CLI 侧） | `super_agent/github/write_client.py` | POST／PATCH／DELETE | 复用 `client.loop()` |
| **命令**（人侧） | `super_agent/issue_cli.py` + `issue_cli_parser.py` + `issue_cli_query.py` | `create`／`comment`／`close`／`label`／`hold`／`open`／`bind`／`projects` | 经 `issue_transport.py` |
| **策略** | `issue_cli.py` 的 `_check()` + `role_config` | 谁能做什么动作 | 不发请求 |
| **首行格式** | `issue_prefix.py` | 五段式首行、键名、守卫 | 不发请求 |
| **标记解析** | `markers.py` | 五段式、QA 结论、PM 裁决、AT 结论、`requirement` 标记 | 不发请求 |
| **线程键** | `issuekey.py` | `owner/repo#N` | 不发请求 |

### 两条 HTTP 路径，各自的唯一出口

```text
引擎读单 ──► github/source.py ──► github/client.py      （GET，带 ETag 缓存与并发闸）
CLI 写单 ──► issue_transport.py ──► github/write_client.py （POST/PATCH/DELETE，复用同一 aiohttp 会话）
```

`client.py` 集中了四个策略：并发上限、ETag 缓存、单循环（`loop()`）、`reset()`。`write_client.py` 的模块文档字符串写明它**刻意复用** `client.loop()`：「a second loop would mean a second connection pool and a second place where concurrency is decided」。

**这是本项目里已经做对的边界。** 新增数据源要复制的是这条形状，不是把 HTTP 散回各模块。

### 读侧接口：`LiveSource`

`github/source.py:29` 起，公开面如下（签名与默认值照抄，可用 `grep -n "def " super_agent/github/source.py` 复核）：

| 方法 | 返回 | 说明 |
|---|---|---|
| `issues(limit=20)` | `list[int]` | 未挂起的 open 单，新到旧 |
| `issues_with_labels(limit=20)` | `(list[int], dict)` | 一次请求同时拿标号与标签 |
| `listing_complete()` | `bool` | 上面那次读是否覆盖了全部 open 单（只有一页） |
| `comments(issue)` | `list[dict]` | 全量评论 |
| `paged(issue, since_id=0, max_pages=10)` | `list[dict]` | 增量翻页，预算内 |
| `title(issue)` | `str` | |
| `flow(issue)` | `str` | 该单的 `flow:at`／`flow:standard` |
| `issue_state(issue)` | `str` | `open`／`closed`／`unknown` |

**评论字典的键是固定的六个**（`source.py` 的 `_normalise`）：`id`、`issue`、`body`、`author`、`created_at`、`session_key`。编排层读 `comment["id"]` 当 cid，读 `body` 解析标记（`engine_parts/consume.py:62`、`review_routes.py:76`、`at_routes.py:54`）。**加新源时这六个键必须齐**，少了 `id` 就没有游标，少了 `body` 就没有标记。

### 另外三个实现

`NullSource`（`source="none"`，什么都不返回）、`FixtureSource`（读本地 fixture 目录）、`BrokenSource`（构造时带错误串，每次调用都抛）。由 `build(cfg)` 按配置里的 `github.source` 选。**这是现有的运行时可替换性**：`cli.py:58`、`engine_parts/collect.py:28`、`reporter.py:33` 都只依赖这个签名。

**「同签名」只对 `NullSource` 与 `FixtureSource` 成立。** `BrokenSource` 只有五个方法（`issues`、`comments`、`paged`、`title`、`issue_state`），**没有 `flow`**；它代表「构造失败的源」，不是一个完整实现。核法：

```bash
<python> -c "
from super_agent.github.source import BrokenSource, NullSource, LiveSource
for cls in (BrokenSource, NullSource, LiveSource):
    print(cls.__name__, sorted(m for m in dir(cls) if not m.startswith('_')))"
```

`LiveSource` 比另外两个多 `issues_with_labels`、`listing_complete`、`page_size`——那三个是 LiveSource 的增量读法，不在协议强制项里。

### 兼容门面

`super_agent/github_source.py` 是一层 17 行的 re-export，保住 27 个测试文件与引擎的历史导入（AST 核 `tests/*.py` 中导入 `github_source` 者，2026-12-06 现取）。它**不是第二实现**，模块文档字符串写明「there is deliberately no POST/PATCH/PUT/DELETE path」。

`launcher_parts/backends.py` 的 `GitHubIssueBackend` 只实现 `key` 能力，回答「单的规范键是什么」，不做读写。

## 二、边界在哪

### 属于源的（换源必然要重写）

- **传输**：URL 形状、鉴权、分页（`Link` 头 vs 游标 vs 时间戳）、限流与重试
- **实体映射**：远端的一条记录怎么变成上面那个六键评论字典
- **标签与状态**：`flow:at`／`stage:on-hold` 在这家的表达方式
- **写入动词**：建单、评论、关单、打标签各是什么请求

### 不属于源的（换源一个字都不用改）

| 关注点 | 载体 | 为什么与源无关 |
|---|---|---|
| 线程键 | `issuekey.thread_key()` | `owner/repo#N` 是**身份**，不是源的属性；键里不带 provider |
| 首行五段式 | `issue_prefix.prefix()` | 人读的格式，与 API 无关 |
| 标记解析 | `markers.parse_five()`／`parse_review()`／`parse_pm_verdict()`／`parse_at_verdict()` | 纯文本解析 |
| 谁能做什么 | `issue_cli._check()` + `role_config` | 权限是本地策略 |
| 游标与去重 | `engine_parts/consume.py` | 依赖 `comment["id"]` 单调递增 |

**判据**：一段代码若出现 `api.github.com`、`/repos/`、`Bearer`、`per_page`、`Link` 之一，它属于源。一段代码若只处理 `id`／`body`／`author` 字段，它属于编排。

### 键里不带 provider（硬约束）

`launcher_parts/backends.py` 的 `IssueRef` 文档字符串把理由写死了：**「Adding a provider must not move a single cursor, and that is exactly what a keyed-with-provider scheme does on the first switch.」**

一旦把源名拼进线程键，切换源的那一刻，同一张单会变成两个线程，所有游标从零开始，历史评论被重读一遍。provider 只能**与键并列携带**（`IssueRef.provider`），不能进键。

### 契约检查（本单新增）

校验分两层，**两层都不是 `isinstance`**：

| 函数 | 核什么 | 不核什么 |
|---|---|---|
| `check_source(src)` | `SOURCE_METHODS` 六个方法是否都是可调用属性（`callable(getattr(...))`） | 签名、返回值、评论键 |
| `check_comments(rows)` | 调用方已持有的评论行是否带齐 `COMMENT_KEYS` 六个键 | 远端数据、分页 |

`isinstance(src, IssueSource)` **会抛 `TypeError`**：`IssueSource` 没有 `@runtime_checkable`。这是有意的——`@runtime_checkable` 只比对方法名，从不读签名，所以 `def comments(self)`（少了一个参数）也会被判为合格，那正是 `fail_loud` §2.3 禁止的「看似完好」。

`LiveSource`／`NullSource`／`FixtureSource` 三者都通过 `check_source`——这条断言就是「协议描述的是现状，不是设想」的证据。`BrokenSource` 不通过（缺 `flow`），按设计如此；它只实现五个方法，并**没有** `issues_with_labels`／`listing_complete`。

## 三、加一个新的怎么加

以 Obsidian 本地 vault 为例。

1. **先定身份。** 一个 vault 里的笔记怎么变成 `owner/repo#N`？必须有稳定且唯一的映射。定不下来就退回问：这里的「单」到底是什么。键不稳定，游标、去重、归档全部失效。
2. **六个方法必须全齐**：`issues`、`comments`、`paged`、`title`、`flow`、`issue_state`（即 `SOURCE_METHODS`）。`check_source` 不区分「必需」与「可选」——一个都不能少，缺哪个就报哪个。
   - 为什么 `paged` 不能省：增量读取是引擎每轮的实际读法，`engine_parts/collect.py` 走的就是它；只实现 `comments` 会让每轮重读全量。
   - 为什么 `title` 不能省：`brief.py:322` 的 `source.title(number)` 与 `engine.py:3532`、`:3837` 的 `self.source.title(issue)` 都在读它——**`markers.py` 不读**（`grep -c "\.title(" markers.py` 为 0）。这是 r2 写错的理由，已按真实调用点更正。
   - `issues_with_labels`、`listing_complete` 不在强制项内：那是 `LiveSource` 的增量读法，不是协议要求。
   - **六个方法可以返回空，但不支持时必须抛错**（`NullSource.flow()` 返回 `""` 是正面例子：空串是可分辨的「没有 flow」；返回 `[]` 表示「没有评论」就不行）。
   - 核法（这段新建的源必须被判缺两个方法，不能通过）：

     ```bash
     <python> -c "
     from super_agent import datasources as d
     class F:
         provider='obs'
         def issues(self,limit=20): return []
         def comments(self,issue): return []
         def flow(self,issue): return ''
         def issue_state(self,issue): return 'unknown'
     print(d.check_source(F()))"
     # → ['obs 不是完整的 IssueSource：缺可调用方法 paged, title']
     ```
3. **按六键映射评论。** `id` 必须在同一张单内单调递增；做不到就用时间戳+序号合成一个整数，但要在实现里写清合成规则。
4. **写侧单独实现。** 评论、关单、打标签各是什么操作。**不允许**在没实现写侧的情况下让读侧看起来能用：`write_client.request()` 的 `_status == 0` 表示传输失败，`request_or_exit()` 必须抛 `SystemExit`——历史上返回 `{}` 让调用方打印「commented … id=None」并记了一条根本没发出去的台账（见该模块文档字符串里的 P0-2）。
5. **注册。** 若只需页面读状态，加进 `launcher_parts/backends.py` 的 `ISSUE_BACKENDS`；若要引擎整条链路可用，按下面的迁移路径落 `datasources/`。
6. **跑契约检查。** `check_source(new_source())` 必须过；再跑 `tests/test_platform_parts.py` 之外与源相关的既有测试。

### 迁移路径（本单不做，只写清）

现状是 `github/` 已经在包内，缺的是**统一入口**。分三步，每步都能停：

| 步 | 动作 | 判据 |
|---|---|---|
| 1 | `datasources/__init__.py` 定义 `IssueSource` 协议（**本单完成**） | 三个现有源都通过 `check_source()` |
| 2 | `github/` 挪进 `datasources/github/`，`github_source.py` 门面改指向 | 27 个测试文件的导入面不变 |
| 3 | `issue_transport.py`／`issue_cli.py` 的写侧也收进 `datasources/github/` | `issue_cli` 只剩策略与 argparse |

**为什么本单只做第 1 步**：第 2、3 步会改 27 个测试文件的导入面，属大改，与本单「零行为改动」的边界冲突。先把协议立住，迁移时每一步都有对照物。

### 反例（会被退回的写法）

| 写法 | 为什么不行 |
|---|---|
| 新源不支持某方法时 `return []` | 「这家没有单」与「读不出来」混成一个答案（`fail_loud.md` §2.3） |
| 线程键拼进 provider | 切源即丢游标（本节硬约束） |
| 在 `issue_cli.py` 里为 Obsidian 加 `if source == "obsidian"` | 策略模块里长出新分支，源越多策略越乱 |
| 写侧没实现，读侧照常返回数据 | 页面显示成功、远端什么都没发生 |
