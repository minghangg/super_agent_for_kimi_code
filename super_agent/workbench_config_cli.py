"""Real CLI matching the schema-v3 config package (V4 §5.8).

    python -m super_agent.workbench_config_cli export --root R --out P
    python -m super_agent.workbench_config_cli preview --root R --package P [--remap k=v ...]
    python -m super_agent.workbench_config_cli apply --root R --package P \\
        --plan-hash HASH --confirm [--remap k=v ...]

``preview`` never writes; it prints a deterministic ``plan_hash`` (no clock).
``apply`` recomputes the same plan from the same package and flags, and refuses
when the hash does not match or the target/file changed since preview.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _agent_doc(root: Path) -> tuple[dict, str]:
    path = root / "config" / "agent.json"
    if not path.is_file():
        return {}, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"{path.name} 读不出：{type(exc).__name__}: {exc}"
    if not isinstance(data, dict):
        return {}, f"{path.name} 顶层不是对象"
    return data, ""


def _load_package(path: str) -> tuple[dict, str]:
    target = Path(path).expanduser()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {}, f"包读不出：{target}（{type(exc).__name__}: {exc}）"
    if not isinstance(data, dict):
        return {}, "包顶层应是 JSON 对象"
    return data, ""


def _body(package: dict, args) -> dict:
    body = dict(package)
    if getattr(args, "include_sensitive", False):
        body["_request_include_sensitive"] = True
    if getattr(args, "allow_legacy_v2", False):
        body["allow_legacy_v2"] = True
    if getattr(args, "confirm_credential_change", False):
        body["confirm_credential_change"] = True
    if getattr(args, "confirm_sensitive_overwrite", False):
        body["confirm_sensitive_overwrite"] = True
    if getattr(args, "remap", None):
        body["remap"] = list(args.remap)
    extra_deletions = list(getattr(args, "deletions", None) or [])
    if extra_deletions:
        body["deletions"] = sorted(set(body.get("deletions") or []) |
                                   set(extra_deletions))
    return body


def _common(parser) -> None:
    parser.add_argument("--root", required=True)
    parser.add_argument("--engine", default=None,
                        help="actual engine config (default <root>/engine.json)")
    parser.add_argument("--remap", action="append", default=[],
                        help="KIND=PATH or OLD=NEW (repeatable)")
    parser.add_argument("--include-sensitive", action="store_true")
    parser.add_argument("--allow-legacy-v2", action="store_true")
    parser.add_argument("--confirm-credential-change", action="store_true")
    parser.add_argument("--confirm-sensitive-overwrite", action="store_true")
    parser.add_argument("--deletions", action="append", default=[],
                        help="explicit dotted deletion path (repeatable)")
    parser.add_argument("--json", action="store_true", help="machine JSON output")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="super_agent.workbench_config_cli",
                                 description="schema-v3 config package CLI")
    sub = ap.add_subparsers(dest="command", required=True)
    p_exp = sub.add_parser("export", help="export a config package (v3)")
    p_exp.add_argument("--root", required=True)
    p_exp.add_argument("--out", required=True)
    p_exp.add_argument("--engine", default=None)
    p_exp.add_argument("--include-sensitive", action="store_true")
    p_exp.add_argument("--json", action="store_true")
    p_prev = sub.add_parser("preview", help="preview import; prints plan_hash, writes nothing")
    _common(p_prev)
    p_prev.add_argument("--package", required=True)
    p_app = sub.add_parser("apply", help="apply an import with matching plan_hash + confirm")
    _common(p_app)
    p_app.add_argument("--package", required=True)
    p_app.add_argument("--plan-hash", required=True)
    p_app.add_argument("--confirm", action="store_true")
    return ap


def _emit(data: dict, as_json: bool = True) -> None:
    print(json.dumps(data, ensure_ascii=False, sort_keys=True, default=str))


def _engine_context(root: Path, args):
    from . import workbench_engine_config as engine_mod

    explicit = args.engine
    if explicit and not Path(explicit).is_absolute() and \
            str(explicit) not in (engine_mod.DEFAULT_LABEL,
                                  engine_mod.EXTERNAL_LABEL):
        explicit = str(root / explicit)
    return engine_mod.resolve(root, explicit=explicit)


def cmd_export(args) -> int:
    from . import workbench_config_io as cfg_io

    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"export: 根目录不存在：{root}", file=sys.stderr)
        return 1
    doc, problem = _agent_doc(root)
    if problem:
        print(f"export: {problem}", file=sys.stderr)
        return 1
    ctx = _engine_context(root, args)
    out = cfg_io.export(root, doc, include_sensitive=bool(args.include_sensitive),
                        engine=ctx)
    if not out.get("ok"):
        print("export 失败：" + "；".join(out.get("errors") or []),
              file=sys.stderr)
        return 1
    dest = Path(args.out).expanduser()
    try:
        if not dest.parent.exists():
            dest.parent.mkdir(parents=True, mode=0o700)
        dest.write_text(out["text"], encoding="utf-8")
        try:
            os.chmod(dest, 0o600)
        except OSError:
            pass
    except OSError as exc:
        print(f"export: 写不出包 {dest}：{type(exc).__name__}: {exc}",
              file=sys.stderr)
        return 1
    ev = out.get("evidence") or {}
    summary = {"path": str(dest), "count": ev.get("members", ev.get("count", 0)),
               "sensitive": bool(ev.get("include_sensitive"))}
    _emit(summary)
    return 0


def cmd_preview(args) -> int:
    from . import workbench_config_service as service

    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"preview: 根目录不存在：{root}", file=sys.stderr)
        return 1
    package, problem = _load_package(args.package)
    if problem:
        print(f"preview: {problem}", file=sys.stderr)
        return 1
    doc, doc_problem = _agent_doc(root)
    if doc_problem:
        print(f"preview: {doc_problem}", file=sys.stderr)
        return 1
    out = service.preview(root, doc, "config_import", _body(package, args),
                          engine=_engine_context(root, args))
    _emit({key: out.get(key) for key in
           ("ok", "code", "errors", "warnings", "evidence")} | {
        "plan_hash": (out.get("evidence") or {}).get("plan_hash", "")})
    return 0 if out.get("ok") else 1


def cmd_apply(args) -> int:
    from . import workbench_config_service as service

    if not args.confirm:
        print("apply: 必须传 --confirm", file=sys.stderr)
        return 2
    root = Path(args.root).expanduser().resolve()
    if not root.is_dir():
        print(f"apply: 根目录不存在：{root}", file=sys.stderr)
        return 1
    package, problem = _load_package(args.package)
    if problem:
        print(f"apply: {problem}", file=sys.stderr)
        return 1
    doc, doc_problem = _agent_doc(root)
    if doc_problem:
        print(f"apply: {doc_problem}", file=sys.stderr)
        return 1
    body = _body(package, args)
    body["plan_hash"] = str(args.plan_hash)
    body["confirm"] = True
    out = service.apply(root, doc, "config_import", body,
                        engine=_engine_context(root, args))
    _emit({key: out.get(key) for key in
           ("ok", "code", "errors", "warnings", "evidence")})
    return 0 if out.get("ok") else 1


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "export":
            return cmd_export(args)
        if args.command == "preview":
            return cmd_preview(args)
        return cmd_apply(args)
    except Exception as exc:                       # noqa: BLE001
        print(f"{args.command}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["build_parser", "cmd_apply", "cmd_export", "cmd_preview", "main"]
