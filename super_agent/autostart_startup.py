"""The startup-folder backend: one ``Spec``, one ``.vbs``, one read-back check.

Why this module exists (#147 QA P1-5)
-------------------------------------
``autostart`` holds two subjects that share nothing but a namespace: *what to
install* (a ``Spec`` rendered into a `.vbs` in the login Startup folder, drop-in
and unprivileged) and *whether the three sides agree* (the ISS-101 check over a
scheduled task, the startup script and the live process). The first is a file
format problem; the second is a registry/process problem. Splitting them is what
lets the check change without re-reading a VBScript encoder.

The split is a move, not a rewrite: every name below is re-exported by
``autostart``, because ``monitor.py`` and ``decide_watch_parts.autostart_install``
call them through that module and a second copy is the defect this repository
keeps paying for.

Why `.vbs` is UTF-16LE + BOM
----------------------------
``WScript`` reads a `.vbs` under the **system ACP** (ANSI code page); UTF-8
without a BOM is usually read as GBK on a Chinese Windows, which garbles a
non-ASCII path. UTF-16LE with a BOM is VBScript's standard encoding and works
under any ACP. Measured: with ACP=65001 a BOM-less UTF-8 file also runs, so the
reason is "does not depend on the ACP setting", not "UTF-8 always breaks".
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

#: `.vbs` encoding and BOM: see the module docstring.
VBS_ENCODING = "utf-16-le"
VBS_BOM = b"\xff\xfe"


@dataclass
class Spec:
    """「装什么」的唯一定义（两个后端共用）。"""

    name: str                  # KimiDecideWatch / KimiMonitor
    script: Path               # 被启动的 .py 绝对路径（module 为空时使用）
    args: list[str] = field(default_factory=list)   # 传给脚本的参数
    workdir: Path | None = None                     # 工作目录（默认脚本所在仓根）
    execute_note: str = ""     # pythonw 降级说明（空＝正常）
    #: ``-m <module>`` 形式的入口（#204 r4）。``launcher`` 这类模块只能按模块名运行：
    #: 按文件路径执行会 `ImportError: attempted relative import`。为空时沿用
    #: ``script``；非空时 ``script`` 只用来推导默认 workdir，不参与命令行。
    module: str = ""
    #: 装这个条目时该让操作者知道的事（#204 r5）。空＝无话可说。渲染器不读它，
    #: 由安装路径打到 stderr —— 一处「配置没声明、于是按默认值跑」若只写在代码里，
    #: 就是一个登录后空转的引擎。
    entry_note: str = ""

    def __post_init__(self) -> None:
        self.script = Path(self.script).resolve()
        if self.workdir is None:
            self.workdir = self.script.parent.parent
        self.workdir = Path(self.workdir).resolve()

    @property
    def startup_file(self) -> Path:
        """`%APPDATA%\\...\\Startup\\<name>.vbs`（可在测试里用 APPDATA 覆盖）。"""
        return startup_dir() / f"{self.name}.vbs"

    def entry_words(self) -> list[str]:
        """The program followed by its own arguments, before any ``Spec.args``.

        Two shapes, one place: ``-m <module>`` when a module is named, otherwise
        the absolute script path. Every renderer (VBS, unit, crontab) asks this
        so a new entry shape cannot be spelled correctly in one and wrongly in
        the other.
        """
        if self.module:
            return ["-m", self.module]
        return [str(self.script)]

    def command_line(self) -> str:
        """`.vbs` 里实际执行的命令行（脚本路径与参数都加引号）。"""
        parts = [f'"{w}"' if " " in w else w for w in self.entry_words()]
        parts += [f'"{a}"' if " " in a else a for a in self.args]
        return " ".join(parts)


def startup_dir() -> Path:
    """登录启动文件夹。`APPDATA` 可覆盖（测试用）；取不到就走已知默认路径。"""
    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    return (Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows"
            / "Start Menu" / "Programs" / "Startup")


def windowless_python() -> tuple[str, str]:
    """取同目录 `pythonw.exe`；拿不到就如实降级并给出说明（不假装）。"""
    exe = Path(sys.executable).resolve()
    cand = exe.with_name("pythonw.exe")
    if cand.is_file():
        return str(cand), ""
    return str(exe), (f"同目录未找到 pythonw.exe（{cand}），降级用 python.exe —— "
                      f"登录时会**弹控制台窗口**")


def render_vbs(spec: Spec, exe: str) -> str:
    """生成 `.vbs` 全文（**内容与时间无关**，保证幂等）。

    QA18-1：正文曾含「生成于 HH:MM」⇒ 跨分钟重装必判不一致并重写，
    幂等事实上不成立。生成时间只出现在 `--dry-run` 的打印里，**不进文件**。
    """
    cmd = f'"{exe}" {spec.command_line()}'
    # VBScript 里字符串中的双引号要写成两个；这里用 _vbs_str 统一处理，避免转义歧义。
    lines = [
        f"' {spec.name} —— 登录自启（issue #18，startup 后端，零提权）",
        "' 删除本文件即取消自启。",
        "' 用 pythonw.exe 隐藏窗口启动；工作目录固定为仓根。",
        "Option Explicit",
        "Dim sh, rc",
        "On Error Resume Next",
        "Set sh = CreateObject(\"WScript.Shell\")",
        "If Err.Number <> 0 Then WScript.Quit 1",
        f'sh.CurrentDirectory = "{spec.workdir}"',
        "If Err.Number <> 0 Then WScript.Quit 1",
        f"rc = sh.Run({_vbs_str(cmd)}, 0, False)",
        "If Err.Number <> 0 Then WScript.Quit 1",
        "WScript.Quit 0",
    ]
    return "\r\n".join(lines) + "\r\n"


def _vbs_str(s: str) -> str:
    """把任意字符串安全地放进 VBScript 的字符串字面量（引号加倍）。"""
    return '"' + s.replace('"', '""') + '"'


def read_vbs(path: Path) -> str:
    """按 `.vbs` 的实际编码读回（带 BOM 的 UTF-16LE 或 ANSI/GBK 兜底）。"""
    raw = path.read_bytes()
    if raw.startswith(VBS_BOM):
        return raw[2:].decode(VBS_ENCODING, "replace")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", "replace")


def write_vbs(path: Path, text: str) -> None:
    """原子写（写 .tmp → fsync → replace）。

    QA18-2：上一版没有 try/finally，`os.replace` 失败（目标只读／同名目录）时
    会遗留 1KB 左右的 `.vbs.tmp`，与「失败不留半写文件」的承诺不符。
    现在失败路径**一定**清理 tmp；成功路径 tmp 已被 replace 移走（unlink 幂等）。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".vbs.tmp")
    data = VBS_BOM + text.encode(VBS_ENCODING)
    try:
        with tmp.open("wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)      # 成功时已不存在；失败时清残file
        except OSError:
            pass


# --------------------------------------------------------------------- 回读校验
def verify_vbs(spec: Spec, exe: str) -> list[str]:
    """读回 `.vbs` 并逐项比对；返回失败项（空＝全过）。"""
    path = spec.startup_file
    if not path.is_file():
        return [f"启动文件不存在：{path}"]
    try:
        text = read_vbs(path)
    except OSError as exc:
        return [f"读不回：{type(exc).__name__}: {exc}"]
    fails: list[str] = []
    if str(spec.workdir) not in text:
        fails.append(f"工作目录不符：期望含 {spec.workdir!r}")
    # #204 r5 QA P2: with a ``module`` entry the command line names ``-m <module>``
    # and not the script path, so comparing against ``spec.script`` reported a
    # failure for every module-shaped spec. Ask ``entry_words`` -- the same
    # function the renderers use -- so "what was written" and "what is expected"
    # cannot become two different questions. The words are joined because a bare
    # ``-m`` would match an unrelated flag.
    entry = " ".join(spec.entry_words())
    if entry not in text:
        fails.append(f"入口不符：期望含 {entry!r}")
    if Path(exe).name not in text:
        fails.append(f"解释器不符：期望含 {Path(exe).name!r}")
    for a in spec.args:
        if a not in text:
            fails.append(f"参数缺失：{a!r}")
    return fails


def diff_summary(old: str, new: str) -> list[str]:
    """给「覆盖」时的变更点摘要（只报有差异的行，最多 6 条）。"""
    o = old.splitlines()
    n = new.splitlines()
    out: list[str] = []
    for i in range(max(len(o), len(n))):
        a = o[i] if i < len(o) else "<无>"
        b = n[i] if i < len(n) else "<无>"
        if a != b:
            out.append(f"行{i + 1}: - {a.strip()[:70]}  + {b.strip()[:70]}")
        if len(out) >= 6:
            break
    return out


#: ``source`` -> the phrase that names where a workbench root came from. A root
#: printed without its source is how the retired key got reported as the
#: environment variable (QA 7276291136 P2-2), so the note and the lookup live
#: beside each other and not in the module that also renders reports.
SOURCE_NOTES = {
    "argument": "--root",
    "env": "$SAFKC_WORKBENCH",
    "named": "engine.workbench_root",
    "legacy": "旧键名（建议改用 $SAFKC_WORKBENCH）",
    "inferred": "反推",
}


def source_note() -> str:
    """Where the ambient root came from, for the register report.

    Asked again rather than threaded through every caller: it is one cheap
    lookup, and a parameter would let a caller pass a stale one. ``--root`` is
    not asked here, because this answers "what does the configuration say".

    Moved here from ``autostart`` (#147 QA round 2, gate ``delivery_check``): a
    new pure function may not land in a file already past the 300 logic lines,
    and "which source answered" belongs with the report that prints it.
    """
    from . import agent_config, workbench_root

    try:
        _root, source = agent_config.root()
    except (workbench_root.WorkbenchRootMissing, agent_config.AgentConfigError):
        return SOURCE_NOTES["argument"]
    return SOURCE_NOTES.get(source, source)


__all__ = ["VBS_BOM", "VBS_ENCODING", "Spec", "diff_summary", "read_vbs",
           "render_vbs", "source_note", "startup_dir", "verify_vbs",
           "windowless_python", "write_vbs"]
