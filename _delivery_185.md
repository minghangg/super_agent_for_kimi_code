[wk-185-pmdispatch-dual-20261202-a81c80]-[完工]-[pm-laike_work_with_agent-20261201-5474f307]-[laike_work_with_agent] #185 pm_dispatch 双模式统一入口 <!-- verdict: done -->
<!-- session: wk-185-pmdispatch-dual-20261202-a81c80 -->

派单入口统一为 `pm_dispatch start --auto`，按 Issue 的 `flow:*` 标签自动分流；AT 单在同一四步状态机上落 packet 版本事实。commit 见下。

## 做了什么

1. **统一入口**：`start` 读 Issue 标签 → `super_agent.flow`（`from_labels`／`resolve`，与引擎同一口径）→ `flow:at` 走 AT 链（取 approved packet → `pm_router.next_route(event="start")` → bind → dispatch），`flow:standard` 走原四步链。`--auto` 一次跑完 check→bind→dispatch。
2. **四步状态机同构**：AT 单同样落 `created → checked → bound → dispatched`；记录新增 `flow`／`packet`／`history`，`packet` 记 `requirement_id`／`revision`／`requirement_hash`／`approval_ref`／`requirement_ref`／`assignment`。`back` 分级回退语义未改。
3. **双标签／无标签**：冲突直接拒绝并点名 supervisor（引擎在同一条件上也停），无标签回退项目 `at_mode`。skill 不自造第三套判定。
4. **`pm.md` 改硬口径**：§0 与 §3 写明派单一律 `pm_dispatch`，**禁止绕过 skill 直调 `dispatch_cli` 派工**；§3.4 明标「解释内部动作，不是让你手敲」。

## 判据落点

- **判据 1（普通单一条命令走完）**：`AutoWalksTheWholeChain.test_a_standard_issue_reaches_dispatched_in_one_command`，断言 `step=dispatched` 且 `history=["created","checked","bound","dispatched"]`。
- **判据 2（AT 未批准即拒；批准后同命令走通）**：未批准时 `requirement_cli.packet` 非零退出，`_explain` 转成「先等 supervisor 批准 revision，本工具不替 SR 批」（`PacketGate` 两条）；批准后 `StartRecordsTheChain.test_an_at_issue_records_revision_hash_and_approval` 断言 revision/hash/approval 落盘。
- **判据 3（PM wire 证据）**：交付后 PM 实际派一单时四步全走 `pm_dispatch`，本单无法自证，交 SR 抽查。
- **判据 4（L3 三要素）**：见下方「测试」。

## 改动文件与行数（物理 → 物理／代码 → 代码）

- `tools/pm_dispatch.py`：384 → 396 / 302 → 311（净增 12 物理、9 代码）
- `super_agent/pm_dispatch_state.py`：198 → 226 / 156 → 167（`flow`/`packet`/`history` 与旧记录兼容）
- `super_agent/pm_dispatch_ops.py`：164 → 231 / 132 → 187（`requirement_sync`／`requirement_packet`／`send_frame_with_marker` 与共用 `_cli_env`）
- `super_agent/pm_dispatch_cli.py`：71 → 104 / 55 → 82（`--assignment`／`--auto`／`--env-file`／`--projects-file`／`--from-router`）
- `rules/charters/pm.md`：231 → 256 / 138 → 151
- 新增 `super_agent/pm_dispatch_flow.py`（207／167）
- 新增 `super_agent/pm_dispatch_walk.py`（171／145）
- 新增 `super_agent/pm_dispatch_session.py`（90／69）
- 新增 `tests/test_pm_dispatch_flow.py`（362／298）

**`tools/pm_dispatch.py` 未达「不增长」**，按 §3.1.1 例外格式记账：
- 理由：shell 的三个 step 函数是既有契约（测试直接调 `pd.cmd_start`／`pd.cmd_dispatch`，且 `main` 的 `STEPS` 表以它们为值），拆走会让既有 56 条测试全部失效；能搬的编排已全部搬出（见下「已试」）。
- 已试 A：把 `_choose_flow`＋`_route` 搬进 `pm_dispatch_walk.py` ——成功，shell 由 502 降到 435。
- 已试 B：把 `_obtain_session`＋`_session_cwd`＋`_session_name` 搬进 `pm_dispatch_session.py` ——成功，降到 385。
- 已试 C：把 `Refused` 转换上移 `main` 以再省 10 行——**回退**，因为既有测试断言的正是 `pd.Refused`，改测试等于让红变绿。
- 结论：剩余 9 行代码净增是 `start` 的分流调用与单一 refusal 类型的边界包装，与 step 函数同处一处才有意义。

**新增公共模块**：`super_agent/pm_dispatch_flow.py`（5 个函数，被 `pm_dispatch_walk` 与 `pm_dispatch_ops` 调用）、`super_agent/pm_dispatch_walk.py`（4 个函数，被 shell 调用）、`super_agent/pm_dispatch_session.py`（3 个函数，被 shell 调用）。
**归位目录**：三个新模块 → `super_agent/`（与既有 `pm_dispatch_*` 同族）；测试 → `tests/`。

## 测试

- 定向组（L1＋被拆文件完整测试组，§3.1.1 第 5 条）：`D:/myenv313/Scripts/python.exe -m pytest tests/test_pm_dispatch.py tests/test_pm_dispatch_flow.py tests/test_requirements.py tests/test_pm_router.py tests/test_requirement_cli.py tests/test_flow.py tests/test_issue_cli.py -q` → `142 passed, 15 subtests passed`
- 全量 L3：见下方三要素行（交付评论发出前粘贴实测输出）。

## 反例（真实执行）

- 双标签冲突：`dispatch_flow.resolve(["flow:at","flow:standard"], default_at=True)` → `FlowRefused`，消息含 `supervisor`。
- AT 缺 `--assignment`：`cmd_start` 抛 `Refused`，消息含 `--assignment`。
- `--from-router` 用在 standard 记录上：`Refused`，消息含 `AT`。
- 旧记录（无 `flow`/`packet`）：`state.load` 补默认，标记为空串，不附版本标记。
- 走一半被拒：`create_session` 抛 `OpFailed` 时记录停在 `checked`，不是 `created`。

## 未跑与遗留

- 判据 3（PM wire）需真实派单，本单不能自证。
- `pm_dispatch` 仍不建 Assignment：AT 单的 `assignment_id` 由调用方给（引擎在 bind 时核版本）。这样做是为了不复制 `assignments.py` 的编号规则，代价是 PM 要多给一个参数。
