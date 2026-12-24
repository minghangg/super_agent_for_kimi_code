"""Persistent, single-controller migration jobs (V4 §7.3)."""
from __future__ import annotations

from .migration_job_confirm import confirm_job, run_job, spawn_worker, status_job
from .migration_job_plan import (
    KINDS, PLAN_VERSION, _clean_problem, _initial_status, _parse_remaps,
    _plan_core, _preview_snapshot, _public_plan, _resolve_package, preview_job,
)
from .migration_job_store import (
    JOBS_DIR, RECEIPT_NAME, _SAFE_RE, _canon, _doc_at, _event, _hash,
    _read_json, _sha_file, _write_json, controller_runtime_root,
    control_revisions, job_dir, jobs_root, list_jobs, list_packages,
    package_digest, query_command, read_receipt, read_status, safe_label,
    target_fingerprint, write_receipt,
)

STATES = ("previewed", "confirmed", "stopping", "exporting", "restoring",
          "starting", "completed", "failed")
preview = preview_job
confirm = confirm_job
status = status_job

__all__ = ["JOBS_DIR", "KINDS", "PLAN_VERSION", "RECEIPT_NAME", "STATES",
           "confirm_job", "control_revisions", "controller_runtime_root",
           "job_dir", "jobs_root", "list_jobs", "list_packages",
           "package_digest", "preview", "preview_job", "confirm", "query_command",
           "read_receipt", "status",
           "read_status", "run_job", "safe_label", "spawn_worker",
           "status_job", "target_fingerprint", "write_receipt"]
