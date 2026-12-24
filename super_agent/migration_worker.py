"""Detached migration worker entry point (V4 §7.3).

Side effects live in ``migration_worker_io`` / ``migration_worker_post`` and the
state machine in ``migration_job_exec``; this module is the stable facade that
the worker subprocess and tests import (including monkeypatchable defaults).
"""
from __future__ import annotations

import argparse

from .migration_job_exec import run_job
from .migration_worker_check import (
    _plan_core, _prepare_clone_restore, _recheck, _recheck_after_stop,
    _restart_after_failure,
)
from .migration_worker_io import (
    _export_package, _inside, _package_ref, _pre_snapshot, _restart_source,
    _restore_target, _rollback_target, _safe_result, _source_documents,
    _source_paths, _source_runtime, _spec_runtime, _stop_source,
    _target_live_problem, _target_lock, _verify_restore_preview,
)
from .migration_worker_post import (
    _effective_check, _git_commit, _page_base, _page_reachable,
    _start_and_wait, _stop_target,
)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m super_agent.migration_worker")
    parser.add_argument("--root", required=True, help="controller root")
    parser.add_argument("--job", required=True, help="migration job id")
    parser.add_argument("--runtime-root", default=None,
                        help="controller runtime root (actual --state-dir)")
    args = parser.parse_args(argv)
    out = run_job(args.root, args.job, runtime_root=args.runtime_root)
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main", "run_job"]
