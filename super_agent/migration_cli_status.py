"""``python -m super_agent.migration status``: read one controller's job file.

Only the authoritative ``migration-jobs/<job_id>/status.json`` under the
controller's resolved runtime root is read.  There is no merge with a target
receipt or another controller's copy.
"""
from __future__ import annotations

import argparse
import json
import sys

from . import migration_jobs as jobs


def parse(argv):
    parser = argparse.ArgumentParser(
        prog="python -m super_agent.migration status",
        description="read one migration job's authoritative controller status")
    parser.add_argument("--root", required=True, help="controller workbench root")
    parser.add_argument("--job", required=True, help="migration job id")
    parser.add_argument("--runtime-root", "--state-dir", dest="runtime_root",
                        default=None,
                        help="controller runtime root (actual --state-dir)")
    parser.add_argument("--json", action="store_true",
                        help="machine-readable status document")
    return parser.parse_args(argv)


def render(status: dict | None, job_id: str, *, as_json: bool = False) -> int:
    if status is None:
        if as_json:
            print(json.dumps({"ok": False, "code": "job_missing",
                              "job_id": job_id,
                              "errors": ["该 controller 下没有这个任务"]},
                             ensure_ascii=False))
        else:
            print(f"migration status: job_missing {job_id}", file=sys.stderr)
        return 1
    if as_json:
        print(json.dumps(status, ensure_ascii=False, indent=1))
    else:
        print(f"job {status.get('job_id')} state={status.get('state')} "
              f"kind={status.get('kind')}")
        for key in ("plan_hash", "package_hash", "package_ref", "source_label",
                    "target_label", "package_label", "target_page_url",
                    "completion_receipt", "code", "error"):
            if status.get(key):
                print(f"  {key}={status.get(key)}")
        if status.get("manual_needed"):
            print("  manual_needed=true（回滚/重启不完整，需人工检查）")
    return 0


def main(argv=None) -> int:
    args = parse(sys.argv[1:] if argv is None else argv)
    status = jobs.read_status(args.root, args.job,
                              runtime_root=args.runtime_root)
    return render(status, args.job, as_json=bool(args.json))


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main", "parse", "render"]
