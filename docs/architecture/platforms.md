# 平台层：Windows 与 Linux

**现在是什么／边界在哪／加新的怎么加。** 三段顺序固定，三份分册都按这个结构写。

## 一、现在是什么

`super_agent/platform_parts/` 是**唯一**决定平台差异的地方。它由 #201 抽出，#203 清掉最后一处私有分支。

| 模块 | 负责 | 公开符号 |
|---|---|---|
| `detect.py` | 这台机器是什么 | `is_windows()`、`platform_name()` |
| `procs.py` | 进程是否活着、它的命令行 | `process_state()`、`process_alive()`、`kill_alive()`、`tasklist_alive()`、`wmic_cmdline()`、`cim_cmdline()`、`proc_cmdline()`、`openprocess_alive()` |
| `filelock.py` | 字节区间 OS 锁 | `acquire()`、`acquire_until()`、`release()` |
| `memory.py` | 物理内存总量 | `total_ram_bytes()`（Windows `GlobalMemoryStatusEx` / POSIX `sysconf`） |
| `subproc.py` | 子进程启动参数 | `quiet_kwargs()`（Windows 隐藏控制台窗口的启动标志） |

包内 `__init__.py` 再导出一次，调用方可以 `from super_agent import platform_parts` 后直接用。

**三点现状值得先知道**：

1. **进程探活有三种答案，不是两种。** `process_state()` 返回 `True`／`False`／`None`，`None` 是「探针本身失败」，不能读成「进程没了」。`process_alive()` 才把 `None` 收敛成 `False`，且只在调用方明确不在乎第三种答案时使用。判例见 `tests/test_platform_parts.py:30` 起的 `Liveness` 与 `TasklistKeepsTheThirdAnswer`。
2. **锁是字节锁，不是文件锁。** `filelock.acquire()` 锁的是一个文件里的一个字节区间，所以同一份文件可以让不同的锁互不干扰（`tests/test_platform_parts.py:187` 的 `ByteLock`）。
3. **探针顺序留在调用方。** `platform_parts` 只提供积木（`wmic`、CIM、`/proc`），哪个先试由决定「结果怎么解释」的那一层的代码定；TTL 缓存也因此留在 `pidlock`（它的测试 patch `pidlock._CMDLINE_CACHE`）。

### 谁在用它

12 个模块直接导入 `platform_parts`（不含包自身的 `__init__.py`；`at_cli` 改经 `procs` 后已不在此列，#203）：

```text
super_agent/autostart_backend.py  autostart_vbs_flow.py   decide_watch.py
super_agent/dev_quota.py         engine_parts/probes.py   ledger_lock.py
super_agent/loopback_bind.py     pidlock.py               session_ledger.py
super_agent/session_map_io.py    session_map_store.py     wss_bus.py
```

覆盖五类用途，与下面边界表逐行对应（一行 = `platform_parts` 的一个模块）：

| 类 | 符号 | 调用方 |
|---|---|---|
| 平台判定 | `is_windows()`／`platform_name()` | `autostart_backend`、`autostart_vbs_flow`、`decide_watch`、`pidlock`、`session_map_io`、`wss_bus`、`loopback_bind` |
| 进程探活（含命令行） | `process_state()`／`process_alive()`／`tasklist_alive()`／`kill_alive()`／`wmic_cmdline()`／`cim_cmdline()`／`proc_cmdline()` | `at_cli`、`decide_watch`、`dev_quota`、`pidlock`、`wss_bus` |
| 文件锁 | `lock_acquire()`／`lock_release()`／`lock_acquire_until()` | `decide_watch`、`ledger_lock`、`session_ledger`、`session_map_store` |
| 子进程参数 | `quiet_kwargs()` | `engine_parts/probes` |
| 内存查询 | `total_ram_bytes()` | `dev_quota` |

`session_map_io` 只用 `is_windows()` 挑打开方式，**不持锁**；真正持字节锁的是 `session_map_store`／`session_ledger`／`ledger_lock` 三处。

### 启动模板

`scripts/windows/start_launcher.ps1` 与 `scripts/linux/start_launcher.sh` 是一对**模板**，不是部署副本。两者的参数集、提示文案、失败行为逐条一致；改一处必须同改另一处，否则就是两个真源。模板本身不含平台判断代码——它调用 `python -m super_agent.cli run`，平台差异由 `platform_parts` 承担。

## 二、边界在哪

### 必须经 `platform_parts`（五类）

| 用途 | 为什么不能直接用标准库 | 承载模块 |
|---|---|---|
| 平台判定 | 全仓只有这一处回答「这是哪个平台」；散落回 `os.name` 就是回归（守卫测试拦这个） | `detect.py` |
| 进程探活 | Windows 用 `OpenProcess`／`tasklist`／`wmic`／CIM，POSIX 读 `/proc`；还要区分「没有这个进程」与「无权限」，三种答案的平台来源都不同 | `procs.py` |
| 文件锁 | Windows 用 `msvcrt.locking`，POSIX 用 `fcntl.lockf`，失败语义不同 | `filelock.py` |
| 子进程启动 | Windows 需要 `CREATE_NO_WINDOW`，否则每次探测都闪一个黑框 | `subproc.py` |
| 内存查询 | Windows `GlobalMemoryStatusEx`，POSIX `os.sysconf("SC_PHYS_PAGES")`，后者还可能根本不存在 | `memory.py` |

**`detect.py` 的 `is_windows()` 有 7 个调用点**：`autostart_backend.py:50`、`autostart_vbs_flow.py:60`、`decide_watch.py:397`、`pidlock.py:111`、`session_map_io.py:49`、`wss_bus.py:2690`，以及 #209 C.8 新增的 `loopback_bind.py`（三处服务端共用的 `SO_REUSEADDR` 策略：Windows 关、POSIX 开，否则 Linux 停服后自己的端口落在 TIME_WAIT 里绑不回来）。上面「覆盖五类用途」的第一类即它——r2 把这张表改成四类时漏了这一行，两处说法因此打架，r3 补回；#209 补第七个调用点。

**没有「路径规范」这一类。** `platform_parts/` 的五个模块里没有路径函数（`grep -ci "path" super_agent/platform_parts/*.py` 只命中 `procs.py:29` 的 `from pathlib import Path` 与 `:181` 的 `/proc/<pid>/cmdline` 读取，都不是路径规范化）。路径统一走标准库 `pathlib`——它已经把分隔符差异封装好了，见下表。

### 可以直接用标准库

| 类型 | 例子 | 判据 |
|---|---|---|
| 纯数据与结构 | `dataclasses`、`NamedTuple`、`Enum` | 不触及操作系统调用 |
| 解析与格式化 | JSON、时间、正则、文本处理 | 同样的输入在两边产生同样的输出 |
| 网络与文件 I/O | `urllib`、`json`、`pathlib` | 标准库已经把平台差异封装好了 |

**判据**：一个模块问了「这是哪个平台」，它就该用 `platform_parts`；一个模块不问，它就不该 import 它。

### 现状守卫（可复跑）

**判据问的是「有没有第二处平台判断」，所以要看代码形态，不是看字面。** 纯 `grep "os\.name"` 会把文档字符串里的叙述也算进去：`at_cli.py:156` 与 `pidlock.py:109` 各有一行说明「这个模块不再自己判断平台」，它们不是判断点。

```bash
# 口径：剥掉行内注释后，找四种代码形态
grep -rn "os\.name ==\|os\.name !=\|sys\.platform\|platform\.system()" \
  super_agent/ --include="*.py" | grep -v platform_parts | grep -v __pycache__
```

**实测（2026-12-06 现取）**：

| 口径 | 命中 | 说明 |
|---|---|---|
| 原始 `grep "os\.name\|sys\.platform"` | 2 | 两条都在文档字符串里，非代码 |
| 上述代码形态口径 | **0** | 判据值 |

这条判据由 `tests/test_platform_parts.py` 的 `NoSecondOpinion.test_only_the_platform_layer_spells_the_platform_noun` 执行，命中即红。

该守卫原本只覆盖 `os.name ==` 与 `os.name !=` 两种写法，而文档判据是四种形态并列——**判据与守卫不等价**，`sys.platform` 那时能悄悄溜过去。本单把测试补到同一组四种形态，两者从此读同一份清单。

## 三、加一个新的怎么加

以 macOS 为例。**顺序不能颠倒**：先让现有代码在目标平台上跑起来，再决定要不要加分支。

1. **先跑测试，不改代码。** `pytest -n 8 tests/` 在目标平台上跑一遍。多数差异会自己暴露成红的用例，比读代码找分支准。
2. **对每个红点问一句：这是平台事实还是业务逻辑？** 平台事实进 `platform_parts`；业务逻辑就地修。
3. **平台事实只加在 `platform_parts` 里，不新增第二个判断点。** 典型落点：
   - `/proc` 在 macOS 上不存在（它用 `sysctl`／`lsof`）⇒ 加在 `procs.proc_cmdline()` 内部，对外签名不变；
   - `/proc` 缺失时 `proc_cmdline()` 应返回 `None`（探针不支持），不是 `""`（命令行是空的）——这两种答案的区别见 `fail_loud.md` §三；
   - 自启后端：macOS 用 `launchd`，加进 `autostart_backend.POSIX_BACKENDS` 与 `default_backend()`，不改 Windows 两条路径。
4. **守卫判据必须仍然为 0。** 新增分支若在 `platform_parts` 之外写了 `sys.platform == "darwin"`，`NoSecondOpinion` 会红，这是设计意图：平台判断应当收敛成一处可改的点。
5. **不允许用「目标平台暂时跑不动」当作跳过守卫的理由。** 守卫只禁止平台名词散落，不禁止在 `platform_parts` 内加分支。

### 反例（会被退回的写法）

| 写法 | 为什么不行 |
|---|---|
| `if sys.platform.startswith("darwin"):` 写在 `procs.py` 之外 | 平台判断散落，加第三个平台时要再找一遍 |
| 新平台不支持时 `return []`／`return None` | 「这台机器不行」与「这里没有」被混成一个答案（`fail_loud.md` §2.3） |
| 用 `try/except ImportError` 探测平台 | 探测失败与依赖缺失无法区分；平台由 `is_windows()`／`platform_name()` 回答 |

### 已知未完成

`platform_parts/__init__.py` 的模块文档字符串写明：POSIX 侧的 `/proc` 在 macOS 上缺失、`systemd` 自启、启动脚本属 #201 的批 2／批 3，**本单不涉及**。macOS 尚未列入支持范围；上面第 3 步的落点是**方法**，不是已完成的实现。
