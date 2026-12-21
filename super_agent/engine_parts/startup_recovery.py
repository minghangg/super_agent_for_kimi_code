"""Recover the outbox before the first round and report startup failure.

Input: explicit Store, allowlist and recover/replay/reconcile/health seams.
Output: recovery details or the startup result. Failure: a failed step writes a
fatal startup health snapshot instead of starting a round; uncertain actions are
never blindly re-sent. The engine owns the operations; this module owns their
order and event shapes.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class RecoveryContext:
    store: object
    projects: object
    now: Callable[[], str]
    mark_recovered: Callable[[], None]


@dataclass(frozen=True)
class StartupContext:
    store: object
    now: Callable[[], str]
    recover: Callable[[], dict]
    replay_prepared: Callable[[], list]
    reconcile_uncertain: Callable[..., list]
    write_health: Callable[..., dict]


def recover(ctx: RecoveryContext) -> dict:
    """Poll the allowlist, then reconcile storage without reissuing actions."""
    if ctx.projects is not None:
        try:
            ctx.projects.poll()
        except Exception as exc:  # noqa: BLE001  hot reload never crashes a round
            ctx.store.log_event({"type": "allowlist.error", "at": ctx.now(),
                                 "error": f"{type(exc).__name__}: {exc}"})
    result = ctx.store.recover_outbox()
    ctx.mark_recovered()
    ctx.store.log_event({
        "type": "outbox.recovered", "at": ctx.now(),
        "replayable": len(result["replayable"]),
        "reconcile": len(result["reconcile"]),
        "moved_to_uncertain": len(result["moved_to_uncertain"])})
    return result


def startup(ctx: StartupContext, probe=None) -> dict:
    """Run recover, replay and remote reconciliation in their required order."""
    out = {"ok": True, "error": "", "recovered": {}, "replayed": [],
           "reconciled": []}
    try:
        out["recovered"] = ctx.recover()
        out["replayed"] = ctx.replay_prepared()
        out["reconciled"] = ctx.reconcile_uncertain(probe)
    except Exception as exc:  # noqa: BLE001  recovery failure is a reportable state
        out["ok"] = False
        out["error"] = f"{type(exc).__name__}: {exc}"
        ctx.store.log_event({"type": "outbox.recovery_failed", "at": ctx.now(),
                             "error": out["error"]})
        ctx.write_health(error=f"outbox recovery failed: {out['error']}",
                         degraded=True, running=False, phase="startup-failed")
        return out
    ctx.store.log_event({
        "type": "outbox.startup", "at": ctx.now(),
        "replayed": len(out["replayed"]),
        "reconciled": [row["outcome"] for row in out["reconciled"]],
        "waiting_person": sum(1 for row in out["reconciled"]
                              if row["outcome"] == "waiting_person")})
    return out


__all__ = ["RecoveryContext", "StartupContext", "recover", "startup"]
