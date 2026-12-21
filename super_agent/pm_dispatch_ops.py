"""The three external commands a PM dispatch runs, and how each is proven.

Why this module exists (#166)
-----------------------------
:mod:`tools.pm_dispatch` decides *which* step runs and *whether* it is allowed to
(step order, the ``back`` grades, the state record). What it must not also carry
is the mechanics of talking to three other entry points: create a session and
prove it came up, post the short order, deliver the frame, archive on the way
back. That was 200 lines of ``subprocess`` and output parsing inside a CLI shell,
which is why the shell could not stay under the 300-line target.

So: this module performs, the shell decides. Nothing here decides whether a step
is legal -- there is no record reading, no gate, no policy. Every function takes
what it needs as arguments and raises :class:`OpFailed` with the reason.

The one rule worth reading twice
--------------------------------
**``activated`` is a marker, not an exit code.** ``dispatch_cli`` exits 0 when the
session was created, which is not the same as the warm-up turn having run: a
session that never read its charter runs a whole turn on defaults and nothing
afterwards shows it. So creation is accepted only when the output carries
``[dispatch] activated (`` *and* a session id (hard constraint 5, ``pm.md`` §3.4).
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
from pathlib import Path

#: ``dispatch_cli.activate_session``'s success line. Anchored at line start so a
#: mention of the phrase inside a task body cannot satisfy it.
ACTIVATED_RE = re.compile(r"^\[dispatch\] activated \(", re.MULTILINE)

SID_RE = re.compile(r"session_[0-9a-f-]{20,}")


class OpFailed(RuntimeError):
    """One external step failed. The message is the whole diagnosis."""


def extract_sid(text: str) -> str:
    """The last full session id in ``text``, or ``""``.

    Last, not first: ``--name`` echo and a banner can both mention ids, and the
    session that was just created is the one printed at the end.
    """
    found = SID_RE.findall(text or "")
    return found[-1] if found else ""


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, check=False, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise OpFailed(f"超时（{timeout}s）：{_short(cmd)}") from None
    except Exception as exc:  # noqa: BLE001  any spawn failure is this step's failure
        raise OpFailed(f"起不来：{type(exc).__name__}: {exc}（{_short(cmd)}）") from None


def _short(cmd: list[str]) -> str:
    shown = " ".join(cmd)
    return shown if len(shown) <= 160 else shown[:157] + "…"


def create_session(name: str, cwd: str, timeout: int = 300, spec=None,
                   profile: str = "") -> dict:
    """Create + warm up; requires the marker **and** a sid.

    Returns ``{"sid", "last", "name"}``. Raises :class:`OpFailed` when the marker
    is absent, when it is present but no sid was printed, or when the command
    timed out -- each with its own sentence, because they need different next
    actions (retry, bind by hand, give up).

    ``spec`` is the project the session serves (P3-2). ``cwd`` stays the
    **execution** directory -- where the process runs -- and the spec travels
    separately, so a QA in the shared session root still reads its own project's
    rules.

    ``profile`` is the role whose model the session should run (P3-3). It is
    passed with ``--project`` so the profile table answers for **that** project:
    without it the dispatcher would pick the model from the session directory's
    basename, which is a directory policy name, not a project. ``credential_ref``
    travels with the spec for the same reason -- one project's token must not be
    answered for another's session.
    """
    cmd = [sys.executable, "-m", "super_agent.dispatch_cli", "--cwd", cwd,
           "--name", name, "--create-session", "--detach",
           "--timeout", str(max(30, timeout))]
    rules = getattr(spec, "rules_root", None)
    if spec is not None:
        cmd += ["--project", str(getattr(spec, "key", "") or "")]
        if rules:
            cmd += ["--rules-root", str(rules)]
        credential = str(getattr(spec, "credential_ref", "") or "")
        if credential:
            cmd += ["--credential-ref", credential]
    if profile:
        cmd += ["--profile", str(profile)]
    got = _run(cmd, timeout)
    blob = f"{got.stdout or ''}\n{got.stderr or ''}"
    lines = blob.strip().splitlines() or [""]
    if not ACTIVATED_RE.search(blob):
        raise OpFailed(
            f"没有看到 `[dispatch] activated (`；rc={got.returncode}；末行：{lines[-1]}。"
            f"没看到这一行就 bind，等于让一个没读章程的会话跑完整轮，事后看不出来")
    sid = extract_sid(got.stdout or "") or extract_sid(got.stderr or "")
    if not sid:
        raise OpFailed(f"activated 已出现但输出里找不到 sid；请手工 --session 绑定。"
                       f"末行：{lines[-1]}")
    return {"sid": sid, "last": lines[-1], "name": name}


def post_comment(project: str, issue, body: str, session_key: str, *,
                 projects_file: str = "", allowlist: str = "",
                 env_file: str = "", dry_run: bool = False,
                 timeout: int = 120) -> str:
    """Post the short order through ``issue_cli comment``.

    ``project`` is passed through **unchanged**: ``issue_cli`` resolves either
    table's key to an ``owner/repo`` itself (``issue_cli._repo``), so the mapping
    has one home instead of one per caller (SR 7343143690).

    The two tables and the credential file are forwarded **when the caller
    named them**: ``start`` may have run with ``--projects-file`` pointing at a
    deployment table, and a comment resolved against a different table than the
    dispatch would be two answers to "which repo is this issue in" (QA
    7340159831 P0-1). Empty means "use the declared default", exactly as the CLI
    itself does.

    The body goes through a temp **file**, because the short order is full of
    backticks and a shell would eat them (``session_contract.md`` §3.1). The temp
    root comes from :mod:`tempfile`, never a literal path (hard constraint 4).
    """
    tmp = Path(tempfile.gettempdir()) / f"pm_dispatch-{int(issue)}-{session_key[-8:]}.md"
    tmp.write_text(body, encoding="utf-8")
    cmd = [sys.executable, "-m", "super_agent.issue_cli", "comment",
           "--role", "pm", "--project", project, "--issue", str(int(issue)),
           "--body-file", str(tmp), "--session-key", session_key]
    for flag, value in (("--projects-file", projects_file),
                        ("--allowlist", allowlist),
                        ("--env-file", env_file)):
        if value:
            cmd += [flag, str(value)]
    if dry_run:
        cmd.append("--dry-run")
    got = _run(cmd, timeout)
    if got.returncode != 0:
        raise OpFailed(f"发评论失败 rc={got.returncode}："
                       f"{(got.stderr or got.stdout or '').strip()[:400]}")
    return (got.stdout or "").strip()


def send_frame(sid: str, body: str, *, timeout: int = 300,
               dry_run: bool = False) -> str:
    """Deliver the frame. ``--dry-run`` prints the command and sends nothing."""
    cmd = [sys.executable, "-m", "super_agent.dispatch_cli", "--session", sid,
           "--detach", "--no-activate", "--timeout", str(timeout),
           "--task", body]
    if dry_run:
        return "[dry-run] " + " ".join(cmd[:-1]) + " --task <正文>"
    got = _run(cmd, timeout)
    if got.returncode != 0:
        raise OpFailed(f"投递失败 rc={got.returncode}："
                       f"{(got.stderr or got.stdout or '').strip()[:400]}")
    return (got.stdout or "").strip()


def archive(sid: str, *, timeout: int = 120) -> str:
    """Archive one session. **Archive, never delete** (hard constraint 6).

    An archived session can be restored and its ledger row survives; a deleted
    one cannot, and the ledger row is what the next "reuse or create" reads.
    """
    cmd = [sys.executable, "-m", "super_agent.console", "archive", sid]
    got = _run(cmd, timeout)
    if got.returncode != 0:
        raise OpFailed(f"归档失败 rc={got.returncode}："
                       f"{(got.stderr or got.stdout or '').strip()[:300]}")
    return (got.stdout or "").strip()


def ctx_gate(sid: str, *, timeout: int = 60) -> dict:
    """Ask the gate for one session, as JSON.

    A subprocess for the same reason ``dispatch_cli`` does it: this keeps the
    import graph small, and the gate's own entry prints the WARN lines that
    explain a misconfigured threshold. Its numbers come from
    ``agent.json``'s ``ctx_gate.thresholds.*`` -- nothing here restates them
    (hard constraint 3).
    """
    got = _run([sys.executable, "-m", "super_agent.ctx_gate", "--id", sid,
                "--json", "--role", "pm"], timeout)
    lines = (got.stdout or "").strip().splitlines()
    if not lines:
        raise OpFailed(f"ctx 门禁无输出（rc={got.returncode}）："
                       f"{(got.stderr or '').strip()[:300]}")
    import json
    try:
        return json.loads(lines[-1])
    except ValueError as exc:
        raise OpFailed(f"ctx 门禁输出不是 JSON：{lines[-1][:200]}（{exc}）") from None


def _cli_env(project: str, issue, env_file: str, projects_file: str) -> list[str]:
    """The ``--env-file``/``--projects-file`` pair, only when declared.

    Passed through rather than resolved here: the PM's own invocation named the
    repository table and the credential file, and a dispatch that read a
    different one than the comment it just posted would be two answers to "which
    repo is this issue in" (hard constraint 2: no project or path in code).
    """
    out = ["--project", str(project), "--issue", str(int(issue))]
    if env_file:
        out += ["--env-file", str(env_file)]
    if projects_file:
        out += ["--projects-file", str(projects_file)]
    return out


def requirement_sync(*, project: str, issue, env_file: str = "",
                     projects_file: str = "", timeout: int = 120) -> str:
    """Rebuild the AT requirement projection from GitHub, once.

    Only called after a packet fetch failed (``pm.md`` §1): the stored
    projection is the normal path, and syncing first would rewrite it on every
    dispatch.
    """
    cmd = [sys.executable, "-m", "super_agent.requirements", "sync",
           *_cli_env(project, issue, env_file, projects_file)]
    got = _run(cmd, timeout)
    if got.returncode != 0:
        raise OpFailed(f"同步需求投影失败 rc={got.returncode}："
                       f"{(got.stderr or got.stdout or '').strip()[:400]}")
    return (got.stdout or "").strip()


def requirement_packet(*, project: str, issue, assignment: str, output: Path,
                       env_file: str = "", projects_file: str = "",
                       timeout: int = 120, sync: bool = False) -> str:
    """Write the approved packet to ``output``; the refusal is the diagnosis.

    ``requirements packet`` is where approval is checked (``dispatch_packet``),
    so a non-zero exit here is the answer "not approved" -- or the real reason,
    which the caller must show rather than paraphrase.
    """
    cmd = [sys.executable, "-m", "super_agent.requirements", "packet",
           *_cli_env(project, issue, env_file, projects_file),
           "--assignment", str(assignment), "--output", str(output)]
    if sync:
        cmd.append("--sync")
    got = _run(cmd, timeout)
    if got.returncode != 0:
        raise OpFailed((got.stderr or got.stdout or "").strip()[:600])
    return (got.stdout or "").strip()


def send_frame_with_marker(sid: str, body: str, marker: str, *,
                           timeout: int = 300, dry_run: bool = False) -> str:
    """Deliver a frame whose text carries the requirement version marker.

    The marker itself is appended by ``pm_dispatch_walk.with_marker`` -- one
    rule for the archive comment and the frame (QA 7338443485 P1). This
    function exists only so the AT path cannot forget to call it: an AT
    delivery without the marker is rejected by the engine and never reaches QA
    (``session_contract.md`` §4).
    """
    from . import pm_dispatch_walk as walk
    return send_frame(sid, walk.with_marker(body, marker), timeout=timeout,
                      dry_run=dry_run)
