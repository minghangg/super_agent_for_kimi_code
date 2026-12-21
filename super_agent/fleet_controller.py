"""The FleetController: one process that owns N project processes (P5-2).

One ``ProjectSpec`` per project, one runtime root per project
(``<control_root>/projects/<key>/runtime``). Per project it **adopts** a process
that is already healthy or **starts** one, and it is the only writer of that
project's lease. It holds no business state - index, outbox, cursor and ledger
stay in the project's own runtime root - so a restart loses nothing.

Restart decision (``decide``), from :func:`super_agent.fleet_lease.assess`:

* ``adoptable`` -> adopt, never spawn (lease + live pid + matching command line
  are all required, so a reused pid is not adopted);
* ``absent`` / ``dead`` -> start;
* ``expired`` / ``revoked`` -> stop the leftover child first, then start - never
  spawn beside it;
* ``unmanaged`` / ``mismatch`` / ``unknown`` -> refuse with the reason. A live
  process this fleet did not start is neither adopted nor duplicated.

Stop (``stop``): revoke the lease -> one graceful signal to **that pid** -> wait
within the budget -> handle only that pid's own tree. Nothing here matches a
process name. Tree cleanup is platform-specific and stated as such: Windows uses
``taskkill /PID <pid> /T /F``; POSIX has no tree cleanup, so a residual reports
``tree_cleanup: "unsupported"`` instead of claiming one.

Autostart: the OS registers **this controller** only, never one entry per
project. This module does not touch ``autostart``; the later card wires that one
entry.

Deferred: a child that outlives its controller is caught here as ``expired`` and
stopped by the next controller. Child-side self-exit on an expired lease needs
``launcher.py`` to read the lease, which is out of this card's scope.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import fleet_lease, platform_parts, project_process
from .pidlock import PidLock
from .project_spec import ProjectSpec

#: Where a project's runtime root lives under the control root.
PROJECTS_DIR = "projects"

#: The child config file (S2 output) under the runtime root.
CHILD_CONFIG_NAME = "engine.json"

#: The controller's own single-instance record.
CONTROLLER_PID_NAME = "fleet_controller.pid"

#: The child's stdout/stderr file, so a spawn does not inherit the console.
CHILD_LOG_NAME = "fleet_child.log"

#: Per-project stop budget when the caller names none.
DEFAULT_STOP_S = 20.0

#: How long a fresh child has to write ``engine.pid`` before the start is refused.
START_TIMEOUT_S = 30.0


class FleetError(RuntimeError):
    """The fleet refused an action; ``reason`` says what to fix.

    ``kind`` is the machine-readable half the CLI turns into an exit code:
    ``busy`` (another controller owns the root), ``project`` (one project
    refused), ``start`` (a child could not be started).
    """

    def __init__(self, reason: str, *, key: str = "", kind: str = "project") -> None:
        super().__init__(reason)
        self.key = key
        self.reason = reason
        self.kind = kind


@dataclass
class Decision:
    """One project's verdict, before any side effect."""

    key: str
    action: str                # adopt | start | restart | refuse
    state: str                 # the lease state it came from
    reason: str
    pid: int | None = None
    lease: dict = field(default_factory=dict)


def command_for(spec: ProjectSpec, runtime_root) -> list[str]:
    """The exact argv a project process is spawned with (S1 headless shape).

    ``--config``/``--state-dir``/``--allowlist`` are **launcher-level** options:
    argparse only accepts them before the subcommand. Emitting them after
    ``run`` made every child die at parse time with "unrecognized arguments"
    (measured 2026-12-14: both projects refused, nothing collected).
    """
    root = Path(runtime_root)
    return [sys.executable, "-m", "super_agent.launcher",
            "--config", str(root / CHILD_CONFIG_NAME),
            "--state-dir", str(root),
            "--allowlist", str(root / project_process.ALLOWLIST_NAME),
            "run", "--headless", "--project", spec.key]


class FleetController:
    """The one owner of a set of project runtime roots.

    Seams: ``spawn(argv, kwargs)``, ``signal(pid)``, ``wait(pid)``, ``alive(pid)``,
    ``cmdline_ok(pid, hash)``, ``terminate(pid)``. ``terminate`` is the only
    force path, so a test **must** inject it: a fake clock would otherwise let a
    case reach the real ``taskkill`` (measured).
    """

    def __init__(self, control_root, specs: dict, *, generation: str | None = None,
                 base: dict | None = None,
                 spawn=None, signal=None, wait=None, alive=None,
                 cmdline_ok=None, terminate=None, sleep=time.sleep,
                 now=time.time,
                 start_timeout_s: float = START_TIMEOUT_S) -> None:
        self.control_root = Path(control_root)
        self.specs = dict(specs)
        self.generation = generation or fleet_lease.new_generation()
        # The deployment layer every child config is built on (charters, models,
        # workbench root). None means the public defaults - a controller that
        # was never handed a deployment runs children without one.
        self._base = base
        self._spawn = spawn or _default_spawn
        self._signal = signal or platform_parts.signal_pid
        self._wait = wait or platform_parts.process_state
        self._terminate = terminate or platform_parts.terminate_tree
        self._alive = alive
        self._cmdline_ok = cmdline_ok
        self._sleep = sleep
        self._now = now
        self._start_timeout_s = float(start_timeout_s)
        self.children: dict[str, object] = {}

    # ------------------------------------------------------------- locations
    def runtime_root(self, key: str) -> Path:
        if key not in self.specs:
            raise FleetError(f"未知项目 {key!r}：{sorted(self.specs)}", key=key)
        return self.control_root / PROJECTS_DIR / key / "runtime"

    def controller_lock(self) -> PidLock:
        return PidLock(self.control_root / CONTROLLER_PID_NAME,
                       argv=["super_agent", "fleet"])

    # --------------------------------------------------------------- prepare
    def prepare(self, key: str) -> Path:
        """Write the child config and its one-entry allowlist. Idempotent."""
        spec = self.specs[key]
        root = self.runtime_root(key)
        root.mkdir(parents=True, exist_ok=True)
        cfg = project_process.build_child_config(spec, root, base=self._base)
        document = project_process.allowlist_document(
            spec, mode=str(cfg.get("mode") or "observe"))
        # S2 generates and creates nothing; writing the two files is ours.
        (root / CHILD_CONFIG_NAME).write_text(
            json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
        (root / project_process.ALLOWLIST_NAME).write_text(
            json.dumps(document, ensure_ascii=False, indent=1), encoding="utf-8")
        return root

    # ---------------------------------------------------------------- decide
    def assess(self, key: str) -> dict:
        return fleet_lease.assess(self.runtime_root(key), project_key=key,
                                  now=self._now(), alive=self._alive,
                                  cmdline_ok=self._cmdline_ok)

    def decide(self, key: str) -> Decision:
        info = self.assess(key)
        state = info["state"]
        pid = info.get("pid")
        if state == "adoptable":
            return Decision(key, "adopt", state, info["reason"], pid, info["lease"])
        if state in ("absent", "dead"):
            return Decision(key, "start", state, info["reason"], pid, info["lease"])
        if state in ("expired", "revoked"):
            return Decision(key, "restart", state, info["reason"], pid, info["lease"])
        return Decision(key, "refuse", state, info["reason"], pid, info["lease"])

    # ----------------------------------------------------------------- start
    def start(self, key: str, *, force: bool = False) -> dict:
        """Adopt, start, or reconcile-then-start one project. Returns a report."""
        decision = self.decide(key)
        if decision.action == "refuse" and not force:
            raise FleetError(f"项目 {key!r} 拒绝启动（{decision.state}）："
                             f"{decision.reason}", key=key)
        if decision.action == "adopt":
            return self._adopt(key, decision)
        if decision.action == "restart":
            cleaned = self.stop(key, reason="expired_lease", wait_s=DEFAULT_STOP_S)
            if not cleaned.get("stopped") and not force:
                raise FleetError(
                    f"项目 {key!r} 的旧进程未停下（{cleaned.get('status')}）："
                    f"{cleaned.get('reason')}；先处理再启动", key=key)
        return self._spawn_child(key)

    def _adopt(self, key: str, decision: Decision) -> dict:
        root = self.runtime_root(key)
        record = {**decision.lease, "generation": self.generation,
                  "controller_pid": os.getpid(), "project_key": key}
        payload = fleet_lease.write(root, record, now=self._now())
        return {"key": key, "action": "adopt", "state": decision.state,
                "pid": payload.get("pid"), "generation": self.generation}

    def _spawn_child(self, key: str) -> dict:
        root = self.prepare(key)
        spec = self.specs[key]
        argv = command_for(spec, root)
        kwargs: dict = {"stdout": None, "stderr": None}
        # Run in the project's checkout only when it exists: a missing cwd is a
        # session problem (reported by preflight), not a reason to pick another
        # directory - the controller never invents where a project lives.
        if Path(spec.cwd).is_dir():
            kwargs["cwd"] = str(spec.cwd)
        kwargs.update(platform_parts.graceful_kwargs())
        log_path = root / CHILD_LOG_NAME
        with log_path.open("ab") as log:
            kwargs["stdout"] = log
            kwargs["stderr"] = log
            proc = self._spawn(argv, kwargs)
        pid = int(getattr(proc, "pid", 0) or 0)
        if pid <= 0:
            raise FleetError(f"项目 {key!r} 的子进程没有 pid", key=key)
        self.children[key] = proc
        record = self._await_identity(key, root, pid)
        payload = fleet_lease.write(root, record, now=self._now())
        return {"key": key, "action": "start", "state": "started",
                "pid": payload.get("pid"), "generation": self.generation,
                "command": argv}

    def _await_identity(self, key: str, root: Path, pid: int) -> dict:
        """Wait for the child's own ``engine.pid`` and build the lease from it."""
        deadline = self._now() + self._start_timeout_s
        while True:
            record = fleet_lease.read_engine_pid(root)
            recorded = int(record.get("pid") or 0)
            if recorded == pid and record.get("cmdline_hash"):
                return {"project_key": key, "pid": pid,
                        "cmdline_hash": record["cmdline_hash"],
                        "generation": self.generation,
                        "controller_pid": os.getpid(),
                        "ttl_s": fleet_lease.DEFAULT_TTL_S}
            state = self._wait(pid)
            if state is False:
                raise FleetError(
                    f"项目 {key!r} 的子进程 pid={pid} 启动即退出（见 "
                    f"{root / CHILD_LOG_NAME}）", key=key)
            if self._now() >= deadline:
                raise FleetError(
                    f"项目 {key!r} 的子进程 pid={pid} 在 "
                    f"{self._start_timeout_s:.0f}s 内没有写出 engine.pid", key=key)
            self._sleep(0.05)

    # ------------------------------------------------------------------ stop
    def stop(self, key: str, *, reason: str = "stopped",
             wait_s: float = DEFAULT_STOP_S) -> dict:
        """Revoke -> grace -> wait -> own tree only."""
        root = self.runtime_root(key)
        info = self.assess(key)
        state = info["state"]
        pid = info.get("pid")
        result = {"key": key, "pid": pid, "state": state, "revoked": False,
                  "sent": False, "stopped": state == "absent",
                  "status": "nothing-to-stop" if state == "absent" else "",
                  "tree_cleanup": "not-needed", "waited_s": 0.0}
        if state == "absent":
            return result
        if state == "dead":
            self._drop_records(root)
            result.update(status="already-dead", stopped=True)
            return result
        if state in ("unmanaged", "mismatch", "unknown"):
            raise FleetError(
                f"项目 {key!r} 不停止（{state}）：{info['reason']}", key=key)
        result["revoked"] = bool(fleet_lease.revoke(root, reason=reason,
                                                    now=self._now()))
        sent, why = self._signal(pid)
        result.update(sent=bool(sent), signal=why)
        if not sent:
            result.update(status="signal-failed", reason=why)
            return result
        started = self._now()
        deadline = started + max(0.0, float(wait_s))
        while self._now() < deadline:
            if self._wait(pid) is False:
                break
            self._sleep(0.05)
        result["waited_s"] = round(max(0.0, self._now() - started), 3)
        if self._wait(pid) is False:
            self._drop_records(root)
            result.update(status="stopped", stopped=True, tree_cleanup="none")
            return result
        cleaned, tree_state = self._terminate(pid)
        result["tree_cleanup"] = tree_state
        if cleaned and self._wait(pid) is False:
            self._drop_records(root)
            result.update(status="stopped-by-tree", stopped=True)
            return result
        result.update(status="timeout", stopped=False,
                      reason=f"pid={pid} 在 {result['waited_s']:.1f}s 内没有退出")
        return result

    @staticmethod
    def _drop_records(root: Path) -> None:
        for path in (fleet_lease.lease_path(root), fleet_lease.engine_pid_path(root)):
            try:
                path.unlink()
            except FileNotFoundError:
                pass

    # ------------------------------------------------------------ lifecycle
    def start_all(self, *, keep_lock: bool = False) -> dict:
        """Start or adopt every project. One project's refusal does not stop the rest.

        The controller lock is the fleet's single-instance record: a second
        controller on the same control root is refused by name (exit code 3 at
        the CLI), never allowed to run beside the first. Re-entering from the
        same pid is fine, which is what lets one process run two phases.
        """
        lock = self.controller_lock()
        ok, info = lock.try_acquire()
        if not ok and not _same_pid(info):
            raise FleetError(
                f"另一控制器持有 {lock.path.name}：{lock.describe(info)}",
                key="", kind="busy")
        reports = {}
        for key in sorted(self.specs):
            try:
                reports[key] = self.start(key)
            except FleetError as exc:
                reports[key] = {"key": key, "action": "refuse",
                                "state": "refused", "reason": exc.reason}
        if not keep_lock:
            lock.release()
        return {"generation": self.generation, "projects": reports}

def _same_pid(info: dict) -> bool:
    try:
        return int((info or {}).get("pid") or 0) == os.getpid()
    except (TypeError, ValueError):
        return False


def _default_spawn(argv: list[str], kwargs: dict):
    """``subprocess.Popen`` with the console hidden where the OS has one."""
    spawn_kwargs = dict(kwargs)
    hidden = platform_parts.quiet_kwargs()
    spawn_kwargs.update(hidden)
    return subprocess.Popen(argv, **spawn_kwargs)


__all__ = [
    "CHILD_CONFIG_NAME",
    "CHILD_LOG_NAME",
    "CONTROLLER_PID_NAME",
    "DEFAULT_STOP_S",
    "PROJECTS_DIR",
    "Decision",
    "FleetController",
    "FleetError",
    "command_for",
]
