"""The one-shot real chain behind ``bootstrap run`` (#P1-3).

A first run is **not** ``init + observe``: it is a throwaway Issue that went
through PM -> WK -> QA -> SR and closed, with the evidence in the thread. This
module orchestrates exactly that, through :class:`bootstrap_port.RealPort` in
production and through any object with the same methods in a test.

The rules that make it safe to hand to a newcomer:

* **nothing is written until ``--repo`` and ``--confirm`` are both given**; the
  repo is never defaulted, so this cannot touch a production repository by
  accident;
* the Issue carries :data:`MARKER`, so a leftover test Issue is recognisable;
* every probe session it created is archived on **both** paths, and the report
  lists what was created and what was cleaned;
* the chain is proven by evidence, not by "the round ran": a PM comment, a
  worker delivery, a QA verdict and a supervisor close must each appear in the
  thread. A missing one fails the run with the step named.
* a mid-run failure still reports what exists and what was cleaned - it never
  pretends the chain completed.

The role hand-offs reuse the real tools (``issue_cli``, ``pm_dispatch_ops``).
There is no second dispatch flow here: this module decides *when* each step
happens and *what counts as proof*, and nothing else.
"""
from __future__ import annotations

import time
import uuid

from . import bootstrap_port
from .bootstrap_port import _port_open

#: Recognisable on a stray Issue, and unique per run so two runs never collide.
MARKER_PREFIX = "bootstrap-probe"

#: Evidence rows, in the order the chain must produce them. Each is a substring
#: the real thread carries: the comment prefix ``issue_cli`` adds, or the verb.
STEPS = (
    ("issue", "created"),
    ("pm", "[PM]"),
    ("worker", "[WK]"),
    ("qa", "[QA]"),
    ("supervisor", "[SR]"),
    ("close", "closed"),
)


class ChainRefused(RuntimeError):
    """The chain cannot start or must stop; the message says which step."""


def marker_of(run_id: str) -> str:
    return f"{MARKER_PREFIX}-{run_id}"


def probe_body(marker: str) -> str:
    """The throwaway Issue's body: what it is, how to recognise it, how to stop."""
    return (
        f"{marker}\n\n"
        "一次性 bootstrap 探针单：用于验证 PM→WK→QA→SR 全链。\n"
        "它由 `python -m super_agent.bootstrap run` 创建，跑完即关闭。\n"
        "看到这行说明可以安全删除／忽略：它不是生产工作。\n")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


class Chain:
    """One run. ``port`` is the outside world; ``sleep``/``clock`` are injected."""

    def __init__(self, port, *, project: str, repo: str, cwd: str,
                 state_dir: str = "", session_cwd: str = "",
                 poll_s: float = 10.0, deadline_s: float = 900.0,
                 launcher: dict | None = None,
                 sleep=time.sleep, clock=time.time, log=print) -> None:
        self.port = port
        self.project = project
        self.repo = repo
        self.cwd = cwd
        self.state_dir = state_dir
        self.session_cwd = session_cwd or cwd
        self.poll_s = float(poll_s)
        self.deadline_s = float(deadline_s)
        # ``{config, allowlist, port, ready_s, stop_s}``; absent means "the
        # caller does not ask for a launcher stage".
        self.launcher = dict(launcher or {})
        self.sleep = sleep
        self.clock = clock
        self.log = log
        self.run_id = uuid.uuid4().hex[:12]
        self.marker = marker_of(self.run_id)
        self.created: list[dict] = []
        self.cleaned: list[dict] = []
        self.issue: int | None = None
        self.sessions: list[dict] = []

    # ------------------------------------------------------------- bookkeeping
    def _note(self, kind: str, ref) -> None:
        self.created.append({"kind": kind, "ref": ref, "at": _now()})

    def _clean(self, kind: str, ref, ok: bool, detail: str = "") -> None:
        self.cleaned.append({"kind": kind, "ref": ref, "ok": bool(ok),
                             "detail": detail, "at": _now()})

    def report(self, *, ok: bool, step: str, error: str = "",
               residue: dict | None = None, launcher: dict | None = None) -> dict:
        return {"ok": bool(ok), "step": step, "error": str(error),
                "marker": self.marker, "repo": self.repo,
                "project": self.project, "issue": self.issue,
                "created": list(self.created), "cleaned": list(self.cleaned),
                "sessions": list(self.sessions), "residue": residue or {},
                "launcher": launcher or {}}

    # ------------------------------------------------------------------ probes
    def _session(self, role: str) -> dict:
        name = f"{role}-bootstrap-{self.run_id}"
        got = self.port.create_session(name=name, cwd=self.session_cwd)
        sid = str(got.get("sid") or "")
        if not sid:
            raise ChainRefused(f"{role} 探针会话没有 sid：{got}")
        self.sessions.append({"role": role, "sid": sid, "name": name})
        self._note("session", f"{role}:{sid}")
        return {"role": role, "sid": sid, "name": name}

    def _frame(self, session: dict, body: str) -> None:
        self.port.send_frame(sid=session["sid"], body=body)

    # ------------------------------------------------------------------- steps
    def _open_issue(self) -> int:
        number = self.port.create_issue(
            project=self.project,
            title=f"[bootstrap] {self.marker}",
            body=probe_body(self.marker),
            labels="flow:standard")
        self.issue = int(number)
        self._note("issue", f"#{self.issue}")
        return self.issue

    def _await(self, needles: tuple, step: str) -> list[dict]:
        """Poll the thread until every needle appears; fail with the step named."""
        started = self.clock()
        seen: list[dict] = []
        while self.clock() - started <= self.deadline_s:
            seen = self.port.list_comments(project=self.project, issue=self.issue)
            blob = "\n".join(row.get("body") or "" for row in seen)
            if all(needle in blob for needle in needles):
                return seen
            self.sleep(self.poll_s)
        raise ChainRefused(
            f"{step} 在 {self.deadline_s:g}s 内没有证据：期望 {needles}，"
            f"实际评论 {len(seen)} 条")

    def _archive_probes(self) -> None:
        for session in self.sessions:
            try:
                self.port.archive_session(sid=session["sid"])
                self._clean("session", session["sid"], True)
            except Exception as exc:  # noqa: BLE001  cleanup reports, never masks
                self._clean("session", session["sid"], False,
                            f"{type(exc).__name__}: {exc}")

    # -------------------------------------------------------------------- run
    def run(self) -> dict:
        """Run the chain. Always archives the probes; never claims success early."""
        step = "start"
        launcher = {}
        try:
            if self.launcher:
                step = "launcher"
                launcher = self._launcher(
                    config=str(self.launcher.get("config") or ""),
                    allowlist=str(self.launcher.get("allowlist") or ""),
                    port=self.launcher.get("port"),
                    ready_s=float(self.launcher.get("ready_s", 60.0) or 60.0),
                    stop_s=float(self.launcher.get("stop_s", 60.0) or 60.0))
                if not launcher["started"]:
                    raise ChainRefused(f"launcher 启动失败：{launcher['error']}")
                if not launcher["healthy"]:
                    raise ChainRefused(f"launcher 健康检查失败：{launcher['error']}")
                if not launcher["stopped"] or not launcher["graceful"]:
                    raise ChainRefused(
                        "launcher 没有优雅停止（未强杀，残留如实保留）："
                        + (launcher["error"] or "graceful signal not delivered"))
                if launcher["residue"].get("residue"):
                    raise ChainRefused(
                        "launcher 停止后有残留："
                        + "; ".join(launcher["residue"]["residue"]))
            step = "issue"
            self._open_issue()
            pm = self._session("pm")
            worker = self._session("worker")
            qa = self._session("qa")
            sr = self._session("supervisor")

            step = "pm"
            self._frame(pm, f"{self.marker} 一次性探针：按任务书派给 worker，"
                            f"完成后交 QA。issue=#{self.issue}")
            self._await(("[PM]",), "pm")

            step = "worker"
            self._frame(worker, f"{self.marker} 交付：在 issue #{self.issue} "
                                f"写 [WK] 交付评论。")
            self._await(("[WK]",), "worker")

            step = "qa"
            self._frame(qa, f"{self.marker} 复核 issue #{self.issue} 的 [WK] 交付，"
                            f"写 [QA] 结论。")
            self._await(("[QA]",), "qa")

            step = "supervisor"
            self._frame(sr, f"{self.marker} 收口 issue #{self.issue}，写 [SR] 结论。")
            self._await(("[SR]",), "supervisor")

            step = "close"
            self.port.close_issue(project=self.project, issue=self.issue)
            self._note("closed", f"#{self.issue}")
            self._archive_probes()
            return self.report(ok=True, step="done",
                               residue=self._residue(), launcher=launcher)
        except Exception as exc:  # noqa: BLE001  every failure still reports
            self._archive_probes()
            return self.report(ok=False, step=step,
                               error=f"{type(exc).__name__}: {exc}",
                               residue=self._residue(), launcher=launcher)

    def _residue(self) -> dict:
        if not self.state_dir:
            return {}
        try:
            return bootstrap_port.residue(self.state_dir)
        except Exception as exc:  # noqa: BLE001  a report, not a new failure
            return {"error": f"{type(exc).__name__}: {exc}"}

    # --------------------------------------------------------------- launcher
    def _launcher(self, *, config: str, allowlist: str, port: int | None,
                  ready_s: float, stop_s: float) -> dict:
        """Start the real launcher, wait for health, stop it, check the residue.

        Returns one stage report: ``started``, ``healthy``, ``stopped``,
        ``residue``, ``error``. A start failure or a health timeout is a failure
        of this stage and still stops whatever did start, so the caller never
        leaves a process behind because a later check failed.
        """
        from . import health as health_mod

        out = {"started": False, "healthy": False, "stopped": False,
               "graceful": False, "pid": None, "port": port,
               "residue": {}, "error": ""}
        handle = None
        try:
            handle = self.port.start_launcher(
                config=config, state_dir=self.state_dir, allowlist=allowlist,
                cwd=self.session_cwd or None)
            out["started"] = True
            out["pid"] = getattr(handle, "pid", None)
            self._note("launcher", str(out["pid"]))
            out["healthy"] = self._await_health(health_mod, handle, port, ready_s)
            if not out["healthy"]:
                out["error"] = ("launcher 未在预算内写出健康快照"
                                f"（pid={out['pid']}）")
        except Exception as exc:  # noqa: BLE001  a stage failure is reported
            out["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if handle is not None:
                stopped = handle.stop(timeout=stop_s)
                out["stopped"] = bool(stopped.get("stopped"))
                out["graceful"] = bool(stopped.get("graceful"))
                if not out["stopped"] and stopped.get("error"):
                    out["error"] = out["error"] or str(stopped["error"])
                out["output"] = (handle.output() if not out["stopped"]
                                 else "")[-800:]
                self._clean("launcher", str(out["pid"]),
                            out["stopped"] and out["graceful"],
                            out["output"] or stopped.get("error") or "")
            out["residue"] = self._residue()
        return out

    def _await_health(self, health_mod, handle, port, ready_s: float) -> bool:
        """Wait for ``health.json`` to say running **and** the UI port to answer.

        Both are required: a snapshot alone proves the loop started, not that
        the page a person opens is listening. A dead child fails immediately
        instead of burning the whole budget.
        """
        started = self.clock()
        path = f"{self.state_dir}/health.json" if self.state_dir else ""
        while self.clock() - started <= ready_s:
            if not handle.alive():
                return False
            snap = health_mod.read(path) if path else {}
            if snap.get("running") and (port is None or _port_open(int(port))):
                return True
            self.sleep(self.poll_s)
        return False


__all__ = ["MARKER_PREFIX", "STEPS", "Chain", "ChainRefused", "marker_of",
           "probe_body"]
