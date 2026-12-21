"""The C2 consumption leg, with every protection ``decide_watch._loop`` has.

Why this is a module of its own (ISS-132 QA P0-1/P0-2/P0-3): the first delivery
copied the *consumption order* out of ``_loop`` and dropped the loop's **guards**.
That is the failure mode this file exists to make impossible to repeat, because
each dropped guard turns a visible fault into a silent one:

* **no supervisor probe** -> a dead supervisor key is never reported. ``_loop``
  runs ``check_supervisor_health`` at the top of every round precisely because
  its two-channel alert (log + ``event.session.supervisor_key_dead``) is the only
  notice anyone gets that notices are being sent into a void;
* **no process heartbeat** -> ``wss_bus.GUARDIAN_THRESHOLDS`` lists
  ``decide_watch`` as a built-in guarded party, so a running leg that never beats
  is reported ``missing`` forever, and the watchdog is trained to ignore it;
* **no liveness interval** -> the patrol runs once per round. A round still
  covers a 20 s long poll, so the patrol fires several times more often than
  ``worker_liveness_interval_s`` asks for, and the ``supervisor`` override stops
  reaching it - which is the one parameter that makes a rescue possible.

The two P1s are the same shape: eviction now **rescans and says so**, and an
unreachable daemon **backs off** instead of raising (the runner would turn the
raise into a health row, which reads as a fault of the leg rather than of the
daemon).

The **sixth** guard is the single-instance probe (#158): the old daemon holds an
OS lock on ``decide_watch.lock``, and this leg used to start regardless - two
writers on one state root, so ``delivery_watch_state.json`` and
``decision_watch.log`` were appended twice. The probe is read-only by
construction: the OS trial lock is the only authority (a pid is never a reason to
start or refuse), it is taken and released on a ``"rb"`` handle, and it runs
before ``gate_check()`` because a resource clash must not be reported as an
unrelated configuration error.

State that must survive between rounds (``liveness_next``, ``backoff``,
``since``) lives on :class:`C2Leg`, one instance per launcher. A module-level
dict would be shared by two launchers in one process - which a test can do.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ..bus_client import PORT, BusError
from .seams import config  # re-exported: the assembly is a host seam

#: Default long-poll wait, matching ``decide_watch.main``'s ``--wait``.
DEFAULT_WAIT_S = 20.0

#: Placeholder for the holder pid when the record cannot be read. The refusal
#: never depends on it - it only stops "could not read" from looking like a pid.
PID_UNKNOWN = "unknown"


def _holder_pid(fh) -> str:
    """The pid in the lock record, or :data:`PID_UNKNOWN`. Never a decision.

    ``decide_watch`` truncates the file and writes the record *over* the locked
    first byte, so a whole-file read raises ``PermissionError`` while the lock is
    held (measured). Reading from offset 1 skips the locked byte; the first byte
    it skips is the ``{`` of that JSON, so it is prepended before parsing.
    """
    try:
        fh.seek(1)
        text = fh.read().decode("utf-8", "replace")
        pid = json.loads("{" + text).get("pid")
        return str(int(pid)) if pid is not None else PID_UNKNOWN
    except (OSError, ValueError, TypeError, AttributeError):
        return PID_UNKNOWN


def lock_holder(lock_path) -> tuple[bool, str]:
    """``(held, holder)`` for ``lock_path``, read-only.

    ``held`` comes from the OS trial lock and nothing else: it is refused only
    when the operating system says the byte is owned. A missing file, an empty
    file, and a lock left behind by a dead process are all "free" - the old daemon
    not running is the normal state, and refusing on it would take the leg down
    exactly when it is the only reader left.

    ``holder`` is the recorded pid for the message, or ``"unknown"``. It is
    deliberately **not** a gate: a record that cannot be parsed, or a pid that has
    exited, must still refuse, otherwise the OS verdict is silently downgraded to
    a pid verdict (the #158 counter-example N7).

    The file is never created: ``"rb"`` on a missing path raises
    ``FileNotFoundError``, which is the "free" answer, not an error to report.

    The two OS calls are ``decide_watch._os_lock`` itself - the owner's own
    primitive - so the probe cannot drift from the dialect it is asking about.
    Both are made from offset 0 because ``msvcrt.locking`` locks and unlocks
    starting at the current position (measured: without the ``seek`` the release
    lands on offset 1 and raises, leaving a phantom holder behind).
    """
    from .. import decide_watch as dw

    path = Path(lock_path)
    try:
        fh = path.open("rb")
    except FileNotFoundError:
        return False, ""
    except OSError as exc:
        # The path exists but cannot be opened at all (a directory, a locked
        # ACL). Unreadable is not "free": whoever owns it is unknown, so refuse.
        raise RuntimeError(
            f"{path.name} 无法读取（{type(exc).__name__}: {exc}）"
            f"；C2 腿拒绝启动") from exc
    with fh:
        try:
            fh.seek(0)
            dw._os_lock(fh)
        except OSError:
            return True, _holder_pid(fh)
        try:
            fh.seek(0)
            dw._os_lock(fh, unlock=True)
        except OSError as exc:
            # The trial succeeded, so this process now owns the byte. Failing to
            # release it would make the next probe (and the old daemon) see a
            # phantom holder - the one outcome a read-only probe must never cause.
            raise RuntimeError(
                f"{path.name} 试锁后无法释放（{type(exc).__name__}: {exc}）"
                f"；C2 腿拒绝启动以免留下假持有") from exc
        return False, ""


class C2Leg:
    """One consumption round per call, carrying the loop's guards and its state.

    ``__call__`` is the thread body the runner schedules, so the same object can
    be registered directly (``rn.register("decide_watch", leg, ...)``).

    The guards run **before** anything can fail: a round whose daemon is down must
    still have probed the supervisor key and beaten, or the two facts that matter
    most during an outage - is the supervisor alive, is this leg alive - are the
    two facts nobody learns.
    """

    def __init__(self, cfg: dict, store, *, bus=None, port: int = 0,
                 dry: bool = False, wait: float | None = None,
                 supervisor: str | None = None,
                 decide_watch_config=None, wait_override: float | None = None,
                 port_override: int | None = None,
                 headless: bool = False, owner: str = "") -> None:
        self.cfg = cfg
        self.store = store
        # S0: ``headless`` declares "this process is a client of the shared
        # daemon, never its host" and is supplied by the headless assembly
        # (S1). It is **not** inferred from the config: an unregistered key
        # would look configured while nothing validated it. ``False`` (the
        # default) keeps the legacy single-project meaning of ``bus=None``.
        self.headless = bool(headless)
        if bus is None and self.headless:
            raise BusError(
                "C2Leg: headless 模式必须注入共享 bus，拒绝回落本地 wss_bus")
        self.bus = bus
        self.port = int(port)
        #: Which project this leg serves. The heartbeat binding refuses a
        #: second, different owner inside one process (S0); claimed here so a
        #: fleet mistake surfaces at construction, not in a swallowed beat.
        self.owner = str(owner or "")
        if self.owner:
            from .. import wss_heartbeat

            wss_heartbeat.claim(self.owner)
        self.dry = bool(dry)
        self.wait_override = wait
        # A caller that already assembled the boundary (a test rig, or a host
        # that wants its own injections) passes it here. Without this seam the
        # leg would re-derive its config on every round and silently discard
        # whatever the caller configured - which is what made the first
        # delivery's guards untestable.
        self._config = decide_watch_config
        self._waits = wait_override
        self._resolved_port = port_override
        # ``None`` means "resolve the way decide_watch does" (config chain).
        # An explicit value is the ``--supervisor`` rescue parameter.
        self.supervisor = "" if supervisor is None else str(supervisor)
        self.liveness_next = 0.0          # first round patrols immediately
        self.backoff = 1.0
        self._prepared = False
        #: One WARN per process, not one per round: the leg runs every interval,
        #: and a registration gap is a standing condition, not an event.
        self._registration_warned = False
        #: Why the ``supervisor_notice`` heartbeat is unregistered, or ``""`` when
        #: it is. Kept **beside** ``last_error`` on purpose (#138): the leg is
        #: healthy and must read ``last_error=""``, while the missing heartbeat
        #: must still be visible. One field cannot carry both stories.
        self.heartbeat_problem = ""
        #: The host's health row for this leg, set by ``register_c2``. ``None``
        #: when the leg is built directly (tests, or the legacy one-shot path),
        #: in which case the reason still reaches ``delivery_log`` and the patrol.
        self.health_row = None

    # ------------------------------------------------------------------ setup
    def prepare(self) -> tuple[float, int]:
        """Configure the module and return ``(wait, port)``. Idempotent.

        The two startup assertions are **not** treated alike (#138, ruling
        ``7199016601``):

        * ``gate_check()`` is the fixture gate - a wrong config must not send, so
          it still refuses;
        * ``notice_registration_problem()`` is about a **missing heartbeat name**,
          and refusing on it took the whole collection leg down (measured:
          ``runs`` 134 → 135 with ``running=false`` and ``last_error`` repeating
          "refused to run", so ``delivery_tick()`` never ran once). A missing
          heartbeat makes one leg invisible; killing the leg stops the feature.
          The lighter fault wins: WARN, continue, and register the name for the
          patrol (see :func:`_ensure_heartbeat_visible`) so ``/healthz`` reports
          it ``missing`` instead of dropping it.

        The single-instance probe (#158) runs between ``configure()`` and
        ``gate_check()``, and the order is the requirement: a resource clash is
        the real reason the leg cannot run, so reporting the fixture gate first
        would name an unrelated config error whenever the old daemon happens to
        hold the lock.
        """
        from .. import decide_watch as dw

        if self._config is not None:
            config_obj = self._config
            waits = float(self._waits if self._waits is not None else DEFAULT_WAIT_S)
            # 0 is not a port: fall back to the documented default exactly like
            # ``seams.config`` does, so the two paths cannot disagree.
            resolved_port = int(self._resolved_port or self.port
                                or getattr(self.bus, "PORT", 0) or PORT)
        else:
            config_obj, waits, resolved_port = config(
                self.cfg, self.store, bus=self.bus, port=self.port,
                wait=self.wait_override, headless=self.headless,
                owner=self.owner)
            self._resolved_port = resolved_port
        dw.configure(config_obj)
        self._refuse_when_lock_held(dw)
        refused = dw.gate_check()
        if refused:
            raise RuntimeError(f"decide_watch refused to run: {refused}")
        unregistered = dw.notice_registration_problem()
        if unregistered:
            self._ensure_heartbeat_visible(dw, unregistered)
        else:
            self._clear_heartbeat_problem()
        self._prepared = True
        return waits, resolved_port

    def _refuse_when_lock_held(self, dw) -> None:
        """Raise when the old daemon owns ``decide_watch.lock`` (#158).

        The raise is the delivery: ``Component.run_once`` turns it into
        ``last_error`` plus ``running=false`` on **this** row, so the launcher and
        the other five legs keep running while the double write stops. A probe
        that cannot answer at all is the same refusal - an unreadable lock is not
        a free one - and the reason still lands on this row, never on the host.
        """
        held, holder = lock_holder(dw.LOCK())
        if not held:
            return
        raise RuntimeError(
            f"decide_watch.lock 被 pid={holder or PID_UNKNOWN} 持有；C2 腿拒绝启动")

    def _patrol(self, dw=None):
        """The module whose registry the patrol reads: the injected bus, or ``wss_bus``."""
        from . import seams

        return seams.patrol_module(self.bus, dw=dw, headless=self.headless)

    def _clear_heartbeat_problem(self) -> None:
        """Drop the reason once the name **is** registered (#138 P2-2).

        ``_ensure_heartbeat_visible`` used to be the only writer, so an operator
        who fixed ``guardian_extra.json`` kept reading ``heartbeat_problem`` on
        ``/healthz`` forever - a standing false alarm on a leg that had healed.
        """
        if not self.heartbeat_problem:
            return
        self.heartbeat_problem = ""
        if self.health_row is not None:
            self.health_row.heartbeat_problem = ""

    def _ensure_heartbeat_visible(self, dw, problem: str) -> None:
        """WARN once, and keep the unregistered name visible on **both** surfaces.

        Three halves, all required by the ruling (``7199016601`` §2.2):

        * **the WARN** goes to ``delivery_log`` - it names the missing heartbeat
          and the file to register it in, so an operator has the fix in hand;
        * **the patrol's view** (``wss_bus`` ``/healthz.guardians``): with the name
          absent from the registry, ``write_heartbeat`` returns early and the
          patrol never iterates it, so it would not be listed at all - the silent
          disappearance the original refusal existed to prevent. Registering the
          name makes the patrol read a file nobody writes and report
          ``state="missing"``, which is exactly the truth;
        * **the host's view** (``runner`` ``/healthz.components.decide_watch``):
          ``last_error`` must stay **empty** (the leg is healthy - it runs), so
          the reason cannot live there. :attr:`heartbeat_problem` carries it on
          the row instead, which is why this is not a silent degrade.
        """
        name = dw.SUPERVISOR_NOTICE_HEARTBEAT
        self.heartbeat_problem = problem
        if self.health_row is not None:
            self.health_row.heartbeat_problem = problem
        if self._registration_warned:
            return
        self._registration_warned = True
        dw.delivery_log(f"WARN 心跳未注册，收单腿继续运行（不再拒绝启动）：{problem}")
        ensure = getattr(self._patrol(dw), "register_guardian", None)
        if callable(ensure):
            try:
                ensure(name, f"heartbeat/{name}.json", 900.0,
                       "decide_watch 主管投递哨（运行时补注册）")
            except Exception as exc:      # noqa: BLE001  visibility is best-effort
                dw.delivery_log(
                    f"WARN 心跳 {name!r} 补注册失败（{type(exc).__name__}: {exc}）"
                    f"⇒ /healthz 看不到它缺失")

    # ------------------------------------------------------------------- round
    def __call__(self) -> dict:
        from .. import decide_watch as dw

        waits, resolved_port = self.prepare()

        # 1) supervisor key probe, at the **top** of the round. ``_loop`` moved it
        #    here for issue #16 P1-3: when the daemon is unreachable the code used
        #    to ``continue`` before the probe, so the one moment the supervisor's
        #    liveness mattered most was the moment nobody checked.
        dw.check_supervisor_health(resolved_port)
        # 2) this leg's own heartbeat. ``decide_watch`` is a built-in guardian;
        #    a running leg that never beats is reported ``missing`` for as long as
        #    it runs, which teaches the watchdog to ignore the field.
        dw._write_hb("decide_watch", {"loop": True})

        try:
            dw.delivery_tick(dry=self.dry)
        except Exception as exc:      # noqa: BLE001  a broken send must not stop the round
            dw.delivery_log(f"delivery_tick 异常（不阻断主循环）：{type(exc).__name__}: {exc}")

        cursor = dw.load_cursor()
        since = int(cursor.get("seq") or 0)
        boot = ""
        health = dw.health(resolved_port)
        if health:
            boot = str(health.get("boot_id") or "")
            if since <= 0:
                since = int(health.get("seq") or 0)
                dw.save_cursor(since, boot)
            elif cursor.get("boot_id") and boot and cursor["boot_id"] != boot:
                # A daemon restart renumbers the ring; rescan from the start.
                since = 0

        data = dw.fetch_events(since, waits, resolved_port)
        if data is None:
            # 3) back off instead of raising. Raising once per jitter would leave
            #    a ``last_error`` row on ``/healthz`` that blames this leg for the
            #    daemon being down, and would skip the retry the next round owes.
            slept = self.backoff
            self.backoff = min(self.backoff * 2, dw.BACKOFF_MAX)
            dw.log(f"daemon 不可达，{slept:.1f}s 后重试")
            return {"events": 0, "since": since, "unreachable": True,
                    "backoff_s": slept}
        self.backoff = dw.BACKOFF_MIN

        delta = dw.notice_cursor_rollback(since, int(data.get("seq") or 0))
        if delta is not None:
            return {"events": 0, "since": 0, "rescan": "cursor_ahead"}

        oldest = int(data.get("oldest_seq") or 0)
        if since and oldest and since + 1 < oldest:
            # 4) the ring evicted rows this cursor never read. The fetch below
            #    would still return what is left, so nothing is *lost* today - but
            #    the rescan is what makes the gap auditable, and it is what keeps
            #    the leg correct if ``/events`` ever gains another lower bound.
            dw.log(f"游标 seq={since} 早于环形缓冲起点 {oldest} ⇒ 有事件被淘汰，全量重扫一次")
            return {"events": 0, "since": 0, "rescan": "evicted"}

        dropped = data.get("dropped") or []
        if dropped:
            dw.log(f"daemon 报了丢失区间（{dropped[-1]}）⇒ 已越过，继续")

        events = data.get("events") or []
        dw.handle(events, dw.supervisor_sid(self.supervisor), self.dry, dw.MAX_AGE_S)
        attempted: set = set()
        dw.handle_supervisor_notices(events, dry=self.dry, port=resolved_port,
                                     attempted=attempted)
        dw._retry_pending(dry=self.dry, port=resolved_port, attempted=attempted)

        # 5) the liveness patrol keeps its own clock. A round is a long poll, not
        #    a fixed interval, so counting rounds would run the patrol several
        #    times per configured interval - and each patrol reads the ledger.
        now = time.time()
        if self.liveness_next <= now:
            dw.worker_liveness_tick(dry=self.dry, port=resolved_port,
                                    supervisor=self.supervisor)
            self.liveness_next = now + dw._liveness_settings()["interval_s"]

        nxt = int(data.get("next_seq") or (since + 1))
        if events:
            since = max(int(ev.get("seq") or since) for ev in events)
        else:
            since = max(since, nxt - 1)
        dw.save_cursor(since, str(data.get("boot_id") or boot))
        return {"events": len(events), "since": since}
