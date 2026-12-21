"""The outside world behind ``bootstrap run``: one small port, two implementations.

``bootstrap run`` must exercise the **real** chain (GitHub issue, real sessions,
real dispatch), but an orchestration that can only be tested against GitHub is
an orchestration nobody can test. So every side effect goes through this port:

* :class:`RealPort` shells out to the tools that already own each step -
  ``super_agent.issue_cli`` for the issue, ``pm_dispatch_ops`` for sessions,
  frames and archiving. No second dispatch flow is invented here.
* a test passes its own object with the same methods.

The port never returns a token value and never takes one: the tools read the
credential themselves, exactly as they do for a person.

:func:`residue` answers the last acceptance question -- after a normal stop, is
anything left behind? It reads the pid lock, the health snapshot and probes the
UI port; it does not start or stop anything.
"""
from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path


class PortError(RuntimeError):
    """One side effect failed. The message names the step, never a secret."""


class RealPort:
    """Every side effect as a subprocess call to the tool that owns it."""

    def __init__(self, *, projects_file: str = "", allowlist: str = "",
                 env_file: str = "", timeout: int = 300) -> None:
        self.projects_file = projects_file
        self.allowlist = allowlist
        self.env_file = env_file
        self.timeout = int(timeout)

    # ------------------------------------------------------------- issue side
    def _issue(self, *argv: str) -> str:
        cmd = [sys.executable, "-m", "super_agent.issue_cli", *argv]
        for flag, value in (("--projects-file", self.projects_file),
                            ("--allowlist", self.allowlist),
                            ("--env-file", self.env_file)):
            if value:
                cmd += [flag, str(value)]
        try:
            got = subprocess.run(cmd, capture_output=True, text=True,
                                 timeout=self.timeout)
        except subprocess.TimeoutExpired:
            raise PortError(f"issue_cli 超时：{' '.join(argv[:2])}") from None
        if got.returncode != 0:
            detail = (got.stderr or got.stdout or "").strip()[:400]
            raise PortError(f"issue_cli {argv[0]} rc={got.returncode}：{detail}")
        return (got.stdout or "").strip()

    def create_issue(self, *, project: str, title: str, body: str,
                     labels: str) -> int:
        out = self._issue("create", "--role", "supervisor", "--project", project,
                          "--title", title, "--body", body, "--labels", labels)
        for token in out.replace("#", " ").split():
            if token.isdigit():
                return int(token)
        raise PortError(f"issue_cli create 没打印单号：{out[:200]}")

    def comment(self, *, project: str, issue: int, role: str, body: str) -> str:
        return self._issue("comment", "--role", role, "--project", project,
                           "--issue", str(int(issue)), "--body", body)

    def close_issue(self, *, project: str, issue: int) -> str:
        return self._issue("close", "--role", "supervisor", "--project", project,
                           "--issue", str(int(issue)))

    def list_comments(self, *, project: str, issue: int) -> list[dict]:
        """Comments as ``{cid, body}``; one JSON-free line per comment.

        ``issue_cli comments`` prints ``time cid first-line``. The first line is
        enough for the marker checks below, and asking for full bodies would
        re-read the whole thread every poll.
        """
        out = self._issue("comments", "--project", project,
                          "--issue", str(int(issue)))
        rows = []
        for line in out.splitlines():
            parts = line.split(maxsplit=2)
            if len(parts) >= 3 and parts[1].isdigit():
                rows.append({"cid": int(parts[1]), "body": parts[2]})
        return rows

    # ----------------------------------------------------------- session side
    def _ops(self):
        from . import pm_dispatch_ops
        return pm_dispatch_ops

    def create_session(self, *, name: str, cwd: str) -> dict:
        return self._ops().create_session(name, cwd, timeout=self.timeout)

    def send_frame(self, *, sid: str, body: str) -> str:
        return self._ops().send_frame(sid, body, timeout=self.timeout)

    def archive_session(self, *, sid: str) -> str:
        return self._ops().archive(sid, timeout=120)

    # ---------------------------------------------------------- launcher side
    def start_launcher(self, *, config: str, state_dir: str, allowlist: str,
                       source: str = "none", mode: str = "observe",
                       cwd: str | None = None):
        """Start the existing launcher as a child process; return its handle.

        The flags are the ones ``super_agent.launcher run`` already takes, so no
        second host is invented: the same process a person would start, with its
        stdout/stderr captured so a start failure has a reason.
        """
        argv = [sys.executable, "-m", "super_agent.launcher",
                "--mode", mode, "--source", source,
                "--state-dir", state_dir]
        if config:
            argv += ["--config", config]
        if allowlist:
            argv += ["--allowlist", allowlist]
        argv.append("run")
        handle = LauncherProcess(argv, cwd=cwd)
        handle.start()
        return handle


def residue(state_dir: str | Path, *, port: int | None = None,
            process_alive=None) -> dict:
    """What a normal stop should have left empty: pid lock, health, UI port.

    Read-only. ``engine.pid`` whose process is gone is a stale lock (residue);
    ``health.json`` saying ``running=true`` after the stop is a crash; a port
    that still accepts a connection is a leftover server. Each is named, not
    guessed.
    """
    from .pidlock import process_alive as _alive

    alive = process_alive or _alive
    root = Path(state_dir)
    out = {"state_dir": str(root), "pid": None, "pid_alive": False,
           "running": None, "port": port, "port_open": None, "residue": []}
    pid_file = root / "engine.pid"
    if pid_file.is_file():
        try:
            info = json.loads(pid_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
        out["pid"] = info.get("pid")
        out["pid_alive"] = bool(out["pid"]) and bool(alive(out["pid"]))
        if not out["pid_alive"]:
            out["residue"].append(f"stale engine.pid pid={out['pid']}")
    health = root / "health.json"
    if health.is_file():
        try:
            snap = json.loads(health.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            snap = {}
        out["running"] = snap.get("running")
        if snap.get("running"):
            out["residue"].append("health.json still running=true")
    if port:
        out["port_open"] = _port_open(int(port))
        if out["port_open"]:
            out["residue"].append(f"port {port} still accepting connections")
    return out


def _port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


class LauncherProcess:
    """One launcher started as a child and stopped **gracefully**, if at all.

    The child gets its own process group so it can be signalled without reaching
    the parent's group or any other directory's launcher:

    * POSIX: ``start_new_session`` then ``SIGTERM`` - the launcher's own
      ``stopcontrol`` handler runs, and **the launcher** writes its clean-stop
      state.
    * Windows: ``CREATE_NEW_PROCESS_GROUP`` then ``CTRL_BREAK_EVENT``, which the
      launcher receives as ``SIGBREAK`` - the same handler, the same clean stop.

    This class never writes ``health.json`` or ``engine.pid``. If the graceful
    signal is not available or the child does not stop within the budget, the
    stop is reported as **not clean** and the residue stays visible: a forced
    kill that then rewrote those files would hide a non-graceful stop, and the
    health snapshot must remain the launcher's own record.
    """

    def __init__(self, argv: list[str], *, cwd: str | None = None,
                 popen=None) -> None:
        self.argv = list(argv)
        self._popen = popen or subprocess.Popen
        self._cwd = cwd
        self._proc = None
        self.pid: int | None = None
        self._log = None

    def start(self) -> int:
        import tempfile

        from . import platform_parts

        self._log = tempfile.TemporaryFile(  # noqa: SIM115  kept until stop()
            mode="w+", encoding="utf-8")
        kwargs = {"stdout": self._log, "stderr": subprocess.STDOUT}
        kwargs.update(platform_parts.subproc.graceful_kwargs())
        try:
            self._proc = self._popen(self.argv, cwd=self._cwd, **kwargs)
        except OSError as exc:
            raise PortError(f"launcher 起不来：{type(exc).__name__}: {exc}") from None
        self.pid = int(self._proc.pid)
        return self.pid

    def output(self) -> str:
        if self._log is None or self._log.closed:
            return ""
        try:
            self._log.flush()
            self._log.seek(0)
            return self._log.read()[-4000:]
        except OSError:
            return ""

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    #: The default wait for a graceful exit. The launcher's own component
    #: shutdown budget is 30s, so a 30s wait here expires at the same instant the
    #: launcher is still finishing -- measured on Linux: ``stopped=False`` while
    #: ``events``/``health`` showed a normal exit at exactly 30s. 60s is that
    #: budget plus room for the loop to notice the signal.
    DEFAULT_STOP_S = 60.0

    def stop(self, *, timeout: float = DEFAULT_STOP_S) -> dict:
        """Send the graceful signal and wait. No forced kill, no state rewrite.

        ``{"stopped", "graceful", "signal", "error"}``. ``stopped`` means the
        child exited within the budget; ``graceful`` means the graceful signal
        was actually delivered (so the launcher ran its own stop path). A child
        still alive afterwards is left alive and reported: killing it would
        leave a residue nobody could distinguish from a crash.
        """
        out = {"pid": self.pid, "stopped": False, "graceful": False,
               "signal": "", "error": ""}
        if self._proc is None:
            out["error"] = "launcher 未启动"
            return out
        if self._proc.poll() is not None:
            out["stopped"] = True
            out["graceful"] = True
            return out
        sent, why = _send_graceful(self._proc)
        out["signal"] = why
        if not sent:
            out["error"] = f"没有可用的优雅停止通道：{why}"
            return out
        out["graceful"] = True
        try:
            self._proc.wait(timeout=timeout)
            out["stopped"] = True
        except subprocess.TimeoutExpired:
            out["error"] = (f"launcher 在 {timeout:g}s 内没有响应 {why}；"
                            "未强杀，残留如实保留")
        finally:
            if self._log is not None:
                try:
                    self._log.close()
                except OSError:
                    pass
        return out


def _send_graceful(proc) -> tuple[bool, str]:
    """Deliver the platform's graceful signal; ``(sent, description)``.

    The choice of signal is a platform fact, so it lives in
    :mod:`super_agent.platform_parts` (``graceful_signal``) -- a second
    ``os.name`` check here would be a second platform opinion.
    """
    from . import platform_parts

    return platform_parts.graceful_signal(proc)


__all__ = ["LauncherProcess", "PortError", "RealPort", "residue"]
