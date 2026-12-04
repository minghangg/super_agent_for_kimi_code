"""Login autostart for ``monitor``, split out of the monitor itself (#204 r5).

Why a module and not more methods
---------------------------------
``monitor.py`` is past the 300 logic-line target and this ticket changed it, so
the change had to pay for itself (``worker.md`` §3.1.1). The autostart half also
shares nothing with the polling half: it renders a ``Spec``, calls PowerShell,
and returns an exit code, while the monitor's own state is a one-line snapshot.
Two subjects in one file is what made the file long in the first place.

Composition, not inheritance
----------------------------
Everything the flow needs arrives through the constructor -- the task name, the
arguments, the working directory, the PowerShell bridge, the state root and the
role named in the dry-run message. The class owns no reference back to
``Monitor``, so it can be driven without building one (``worker.md`` §3.1: a
base class reaching into ``self._foo`` is a mixin, whatever file it lives in).

The entry points at the launcher
--------------------------------
``monitor.py`` is not runnable: ``missing_injections()`` lists seven values its
host must supply and argparse accepts none of them. It is also not a leg of
``launcher run`` (the retirement is recorded in ``wss_bus.GUARDIAN_THRESHOLDS``).
So the POSIX entry names ``python -m super_agent.launcher run`` -- the one
self-sufficient entry -- and passes no ``--config``: this module reads no engine
config file, and a path invented here would be a guess wearing a fact's clothes.
:mod:`super_agent.autostart_entry` holds the flag list and its reasons.
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import autostart, autostart_backend, autostart_entry
from . import autostart_vbs_flow as _vbs_flow

EXIT_OK = 0
EXIT_REGISTER_FAILED = 3
EXIT_VERIFY_FAILED = 4
EXIT_UNINSTALL_FAILED = 5
EXIT_STARTUP_INSTALL_FAILED = autostart.EXIT_STARTUP_INSTALL_FAILED
EXIT_STARTUP_UNINSTALL_FAILED = autostart.EXIT_STARTUP_UNINSTALL_FAILED

#: The scheduled task and the script it names. A deployment that renames the task
#: changes ``autostart.tasks``; this default is the public floor.
DEFAULT_NAME = "KimiMonitor"
DEFAULT_ARGS = ["--interval", "45"]


#: The two PowerShell bodies, kept as module constants rather than inline
#: templates. ``{}`` inside them is PowerShell syntax, so the strings are plain
#: and the four values arrive by ``replace`` on their own token -- an f-string or
#: ``.format`` would have needed every brace doubled, and the doubled braces are
#: what made the first version of this file hard to read (#204 r5).
_REGISTER_PS = (
    "$ErrorActionPreference='Stop';"
    "try {"
    " $a = New-ScheduledTaskAction -Execute 'EXE' -Argument 'ARGS'"
    " -WorkingDirectory 'WORKDIR';"
    " $t = New-ScheduledTaskTrigger -AtLogOn;"
    " $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries"
    " -DontStopIfGoingOnBatteries -RestartCount 3"
    " -RestartInterval (New-TimeSpan -Minutes 1);"
    " Register-ScheduledTask -TaskName 'NAME' -Action $a -Trigger $t -Settings $s"
    " -Force | Out-Null;"
    " Write-Output '{\"ok\":true}'"
    "} catch {"
    " Write-Output ('{\"ok\":false,\"err\":' +"
    " (ConvertTo-Json ([string]$_.Exception.Message)) + '}')"
    "}"
)

_UNREGISTER_PS = (
    "$ErrorActionPreference='Stop';"
    "Unregister-ScheduledTask -TaskName 'NAME' -Confirm:$false"
    " -ErrorAction SilentlyContinue;"
    "Write-Output '{}'"
)


class Autostart:
    """Install/uninstall one ``Spec`` through whichever backend the host has."""

    def __init__(self, *, name: str = DEFAULT_NAME, args=None, workdir,
                 ps_json, state_root=None, config_path=None,
                 supervisor_role: str = "supervisor",
                 script: Path | None = None) -> None:
        self.name = name
        self.args = list(args if args is not None else DEFAULT_ARGS)
        self.workdir = workdir
        self._ps_json = ps_json
        self.state_root = state_root
        self.config_path = config_path
        self.supervisor_role = supervisor_role
        self.script = Path(script) if script else Path(__file__).with_name("monitor.py")

    def _spec(self) -> autostart.Spec:
        """The autostart definition, pointed at the launcher (see module note)."""
        _exe, note = autostart.windowless_python()
        spec = autostart.Spec(name=self.name, script=self.script,
                              args=self.args, workdir=self.workdir,
                              execute_note=note)
        return autostart_entry.spec_for(
            spec, state=self.state_root, config_path=self.config_path,
            workbench=self.workdir)

    def _norm_backend(self, backend: str) -> str:
        name, problem = autostart_backend.resolve(backend)
        if problem:
            print(f"[autostart] {problem}", file=sys.stderr)
            return autostart_backend.detect_default()
        return name

    def task_spec(self) -> dict:
        """计划任务定义（scheduled 后端；注册与回读用同一份）。"""
        exe, note = autostart.windowless_python()
        script = str(self.script)
        return {"name": self.name, "execute": exe,
                "arguments": '"{}" {}'.format(script, " ".join(self.args)),
                "workdir": str(self.workdir), "script": script, "execute_note": note}

    def query_task(self):
        # The braces below belong to PowerShell, so the string is not an f-string:
        # doubling them just to satisfy a format call is what made the first
        # version of this file unreadable (``#204`` r5). The name goes in by
        # ``replace`` instead, which cannot rewrite a brace.
        ps = (
            "$ErrorActionPreference='Stop';"
            "$t = Get-ScheduledTask -TaskName 'NAME' -ErrorAction SilentlyContinue;"
            "if (-not $t) { Write-Output 'null'; exit 0 };"
            "$a = $t.Actions[0];"
            "$o = [ordered]@{ name=$t.TaskName; state=[string]$t.State;"
            " execute=$a.Execute; arguments=$a.Arguments; workdir=$a.WorkingDirectory };"
            "Write-Output ($o | ConvertTo-Json -Compress)"
        ).replace("NAME", self.name)
        rc, obj, _raw = self._ps_json(ps)
        return obj if rc == 0 and isinstance(obj, dict) else None

    def print_spec(self, spec: dict) -> None:
        print("[autostart] 计划任务定义（干跑，未注册）：")
        for k in ("name", "execute", "arguments", "workdir"):
            print(f"  {k:<11}: {spec[k]}")
        print("  Trigger    : AtLogOn（登录时）")
        print("  Settings   : AllowStartIfOnBatteries / DontStopIfGoingOnBatteries / Restart×3")
        if spec.get("execute_note"):
            print(f"  ⚠ {spec['execute_note']}", file=sys.stderr)

    def startup_install(self, dry_run: bool = False) -> int:
        exe, note = autostart.windowless_python()
        return _vbs_flow.install(self._spec(), exe, note, dry_run=dry_run,
                                 exit_failed=EXIT_STARTUP_INSTALL_FAILED)

    def startup_uninstall(self, dry_run: bool = False) -> int:
        """QA18-4：uninstall 曾忽略 --dry-run 仍真删；干跑语义在共享模块里。"""
        return _vbs_flow.uninstall(self._spec().startup_file, dry_run=dry_run,
                                   exit_failed=EXIT_STARTUP_UNINSTALL_FAILED)

    def install(self, dry_run: bool = False, backend: str = "") -> int:
        backend = self._norm_backend(backend)
        if backend == "startup":
            return self.startup_install(dry_run=dry_run)
        if backend in autostart.POSIX_BACKENDS:
            spec = self._spec()
            if spec.entry_note:
                print(f"[autostart] 注意：{spec.entry_note}", file=sys.stderr)
            return autostart_backend.posix_install(
                backend, spec, sys.executable, dry_run=dry_run)
        spec = self.task_spec()
        if spec.get("execute_note"):
            print(f"[autostart] 警告：{spec['execute_note']}", file=sys.stderr)
        if dry_run:
            self.print_spec(spec)
            print("[autostart] 当前注册状态：%s" % ("已存在" if self.query_task() else "未注册"))
            print(f"[autostart] 真实注册需提升权限的终端（且属 {self.supervisor_role} 动作），"
                  f"本命令到此为止。")
            return EXIT_OK
        ps = _REGISTER_PS.replace("EXE", spec["execute"]).replace(
            "ARGS", spec["arguments"]).replace(
            "WORKDIR", spec["workdir"]).replace("NAME", spec["name"])
        rc, obj, raw = self._ps_json(ps)
        if rc != 0 or not isinstance(obj, dict) or not obj.get("ok"):
            err = (obj or {}).get("err") if isinstance(obj, dict) else raw
            print(f"[autostart] 注册失败：{err}", file=sys.stderr)
            return EXIT_REGISTER_FAILED
        actual = self.query_task()
        if not actual:
            print("[autostart] 注册返回成功，但回读查无任务", file=sys.stderr)
            return EXIT_VERIFY_FAILED
        print("[autostart] 注册成功并已回读验证：")
        for k in ("name", "state", "execute", "arguments", "workdir"):
            print(f"  {k:<11}: {actual.get(k)}")
        return EXIT_OK

    def uninstall(self, backend: str = "", dry_run: bool = False) -> int:
        backend = self._norm_backend(backend)
        if backend == "startup":
            return self.startup_uninstall(dry_run=dry_run)
        if backend in autostart.POSIX_BACKENDS:
            return autostart_backend.posix_uninstall(
                backend, self._spec(), dry_run=dry_run)
        if dry_run:
            print("[autostart] backend=scheduled（干跑，未卸载）："
                  f"将执行 Unregister-ScheduledTask -TaskName '{self.name}'")
            print("[autostart] 当前注册状态：%s" % ("已存在" if self.query_task() else "未注册"))
            return EXIT_OK
        ps = _UNREGISTER_PS.replace("NAME", self.name)
        self._ps_json(ps)
        if self.query_task():
            print(f"[autostart] 卸载后仍能查到任务 {self.name}", file=sys.stderr)
            return EXIT_UNINSTALL_FAILED
        print("[autostart] 已卸载（回读确认查无）")
        return EXIT_OK


__all__ = [
    "DEFAULT_ARGS",
    "DEFAULT_NAME",
    "EXIT_OK",
    "EXIT_REGISTER_FAILED",
    "EXIT_STARTUP_INSTALL_FAILED",
    "EXIT_STARTUP_UNINSTALL_FAILED",
    "EXIT_UNINSTALL_FAILED",
    "EXIT_VERIFY_FAILED",
    "Autostart",
]
