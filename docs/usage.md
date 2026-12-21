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

## 6. 改配置的入口

改键先查 `docs/config.md` 的合法键表——未知键=拒起。模式/阈值类的行为差异，
改配置即可验证：`cli inspect` 看解析，`doctor` 看运行面。
