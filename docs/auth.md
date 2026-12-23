# `auth/`：只放指针，永不入值

`auth/` 在本仓是**凭据指针层**，不是凭据仓库。

## 三条硬规则

1. **凭据值只落在 `auth/` 或环境变量里，两者都不入 git。** `auth/github.env` 与
   `auth/projects/<项目键>.env` 里 `GITHUB_TOKEN=<值>` 那一行就是值本身（读侧只认这一行）；
   本目录整目录被忽略，所以它进不了仓库。配置包默认不带 `auth/`；只有显式
   `include_sensitive=true` 导出的敏感包才会携带，并须在导入时再次确认（见 `docs/config.md` 第 9 节）。
2. **本目录整个被 `.gitignore` 忽略，且 `tools/privacy_gate.py` 把它列为运行期前缀。**
   目录下任何文件被跟踪，门禁就判 `runtime path tracked (prefix auth/)` 并 rc=1。
   连说明文档也不行——所以说明放在本文件。
3. **不读取、不复制、不打印任何真实值。** 排查问题只引用变量名与指针路径；
   页面与 API 只给掩码（#182）。

## 允许出现的三种内容

| 形态 | 例 | 说明 |
|---|---|---|
| 变量名（右侧空） | `GITHUB_TOKEN=` | 只登记名字 |
| 指针路径 | `SSH_KEY_PATH=<文件系统路径>` | 值是「去哪里找」，不是凭据本身 |

**`auth/` 不在克隆里预置**：它被 `.gitignore` 整目录忽略，连占位文件也不跟踪，所以
`git clone` 之后**没有这个目录**。需要放指针时自己建：

```
mkdir -p auth && touch auth/github.env
```

用 `touch`（或编辑器新建空文件）而**不要**用 `printf 'GITHUB_TOKEN=\n'`：后者写出的是
「有这一行但值为空」，而空值会被判成**配坏了**并报错（#182），不是「未配置」。
空文件本身也是同理被判为无效——但它至少是个明确起点，填上值即可。

目录一旦有文件被跟踪，门禁就判 `runtime path tracked (prefix auth/)` 并 rc=1。这不是
限制，是设计：凭据指针不该随仓分发。占位文件在这里没有意义，所以不放。

## 不允许出现

- `KEY=<一段真实值>`（任何长度、任何字符集）；
- 私钥文件本体；
- 带 `Bearer` 的完整请求头；
- 从别的仓复制来的 `.env`。

## PAT 需要什么 scope

数据源设成 `live` 时，引擎用环境变量 `GITHUB_TOKEN` 只读 Issue 评论（`super_agent.github.token` 只读这一个变量名）。

| 要读的仓 | 需要的最小 scope |
|---|---|
| 公开仓 | `public_repo`（经典 PAT）。只为读还嫌大就换 fine-grained PAT：Repository permissions → **Issues: Read-only** 即可 |
| 私有仓 | 经典 PAT 需要 `repo`；fine-grained 则对目标仓开放 **Issues: Read-only**（私有仓的读权限隐含在仓库访问里） |

**只读 Issue 不需要写权限。** 采集侧只发 `GET`；本仓唯一会写 Issue 的路径是 `issue_cli`／`comment`，那是人手动跑的，与引擎轮询用的 token 无关。给引擎的 token 收窄到只读是应当的默认。

判据：token 权限不足时，`once --source live` 以 rc=1 结束并打出 `warning: issues: SourceError: …`，不会静默返回零条。

## 每个项目一把凭据（#182）

一个部署可以让**不同 GitHub 项目用不同账户的 token**。顺序固定为三级，逐级回落：

1. `auth/projects/<项目键>.env` —— 项目专属；
2. `--env-file`，或配置声明的 `github.token_file`（默认 `auth/github.env`）；
3. 环境变量 `GITHUB_TOKEN`（名字来自 `github.token_env`）。

全缺时报错**点名项目与三条路径**，不猜。项目键只允许小写字母、数字与 `. _ -`，
拒绝而不是清洗：清洗会让 `a/b` 与 `a_b` 写进同一个文件，而操作者以为配了两个项目。

两级顺序各自的先后（引擎文件优先、CLI 环境优先）**没有改**，项目级只是插到最前面；
所以没有项目级凭据的部署，行为一字不变。

**写入走配置中心的 `project_credential_set`**（路由可见，配置页不列字段），
与密码同一套 preview → confirm → 快照回滚。页面只给「已配置／未配置 ＋ 尾 4 位掩码」，
**不回显全文**。

## git 引用只登记，不代管（#182）

`allowlist.json` 的项目条目可写 `credentials.git`，只有两个字段：

| 字段 | 是什么 | 不是什么 |
|---|---|---|
| `helper` | credential helper 名（如 `manager-core`） | 不含凭据值 |
| `ssh_key_path` | **指向**私钥文件的路径 | 不是私钥内容 |

贴进私钥块头（`-----BEGIN … PRIVATE KEY-----`）、换行或未知字段都会被 schema 拒绝——
一份进了 `allowlist.json` 的私钥就进了 git 历史。

## 与门禁的关系

`tools/privacy_gate.py` 的 `PATTERNS` 里有 `credential value` 一条，拦的是
「键名 ＋ 赋值 ＋ 长字面量」这个形状。它拦不住「值被贴进 `.md` 正文」这种形态，
所以本目录的第三与不出现清单靠人守，不靠机器。两道门都要。

`auth/` 整个在 `RUNTIME_PREFIXES` 里，所以 `auth/projects/*.env` **天然不入库**：
一旦有文件被跟踪，门禁就判 `runtime path tracked (prefix auth/)`，不需要为项目凭据
再加一条重复的路径正则（#182 正文点名要的那条规则，目录这一半已由它覆盖）。

「值被贴进某个正常源文件」那一半由 #182 新加的 `CREDENTIAL_FORMS` 拦：
`GITHUB_TOKEN=…`、`GH_PAT=…`、`API_KEY=…`、`SSH_KEY=…` 这类「大写键名 ＋ 16 位以上
字面量」的行，出现在任何被跟踪文件里即红。**假值同样命中**——形状就是规则，
所以测试里的假 token 应当写成片段拼接，`SSH_KEY_PATH=<路径>` 仍合法（那是指针）。

## 与 `data/` 的区别

`data/` 是运行态（可删、可重建、永不入库）；`auth/` 是凭据指针（可删，但要重建）。
两者都不入 git，理由不同：一个是运行产物，一个是敏感内容。
