"""One project process, one child configuration: the S2 generator (P5-1).

What this module is
-------------------
The fleet (05_多项目运行与聚合 P5) is one FleetController plus one headless
project process per project. Each process needs a config of its own:
this repo, this runtime root, this project's session files, this project's
credential, this project's cwd. :func:`build_child_config` produces it and is a
pure function - no file is read, no directory created, no process started.

Inputs and outputs
------------------
* in: a :class:`~super_agent.project_spec.ProjectSpec` and ``runtime_root`` (the
  caller's ``projects/<key>/runtime``; this module never builds a slug and never
  appends ``projects/...`` - the controller owns that layout);
* out: a validated ``config`` dict for ``launcher run --headless`` (S1) and,
  through :func:`allowlist_document`, the one-entry allowlist it points at.
  ``_project_process`` carries the key, root and credential **pointer name** for
  S3; underscore keys are exempt from ``config.validate`` by design.

Rules the shape encodes
-----------------------
* **identity comes from the spec, never from cwd.** ``github.repo`` is
  ``spec.repo``; no repo, key or rules root is derived from a directory.
* **one project, one allowlist entry**, built from the spec's own
  ``rules_root``/``source``/``credential``/``model_profile``/``agent_runtime``.
* **session files belong to the runtime root**: ``state_dir`` and
  ``engine.session_state_dir`` both point there, so ``sessions.json``,
  ``issue_sessions.json`` and ``ledger.jsonl`` resolve there and nowhere else.
* **no global credential fallback**: a deployment token pointer is dropped and
  :func:`project_token` raises instead of answering with it.

Seams
-----
S1 accepts ``--headless`` (Engine＋C2, zero binds). This module does **not** wire
the launcher: S3's controller calls :func:`build_child_config`, writes
:func:`allowlist_document` to ``engine.project_allowlist``, starts
``launcher run --headless --project <key>``, and uses :func:`project_token` when
it builds the live GitHub source.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from . import config as config_mod
from . import credential_ref
from .config_defaults import ALLOWED_KEYS
from .project_spec import DEFAULT_PROVIDER, ProjectSpec, ProjectSpecError

#: The child allowlist file name under the runtime root.
ALLOWLIST_NAME = "allowlist.json"

#: The exempt underscore key S3 reads and the engine ignores.
PROCESS_META_KEY = "_project_process"

#: ``github`` keys a project's ``source_options`` may set; the rest stay in the
#: plugin namespace (``sources.<provider>.options``).
_GITHUB_KEYS = ALLOWED_KEYS["github"]

#: Deployment-level token pointers a project process must never carry.
_TOKEN_POINTERS = ("token_file", "token_env")


class ProjectConfigError(ValueError):
    """A spec that cannot become one process's configuration, or why."""


def _absolute(path, label: str) -> Path:
    """A path that must not move with the process's cwd."""
    text = str(path).strip() if path is not None else ""
    if not text:
        raise ProjectConfigError(f"{label} 不能为空")
    resolved = Path(text).expanduser()
    if not resolved.is_absolute():
        raise ProjectConfigError(f"{label} 必须是绝对路径，实际 {text!r}")
    return resolved


def _clean_ref(spec: ProjectSpec) -> str:
    """The pointer name; refused when it is not a reference."""
    ref = str(spec.credential_ref or "").strip()
    if not ref:
        return ""
    if (len(ref) > credential_ref.MAX_REF_LEN
            or any(m in ref for m, _w in credential_ref.KEY_MATERIAL_MARKERS)):
        raise ProjectConfigError(
            f"项目 {spec.key!r} 的 credential_ref 不是指针：{ref[:24]!r}…")
    return ref


def credential_path(spec: ProjectSpec, *,
                    project_dir=None) -> tuple[Path | None, str]:
    """``(pointer, problem)`` for this project's GitHub credential **file**.

    A ref is a pointer: empty -> ``<dir>/<key>.env``; a name ->
    ``<dir>/<name>.env``; a path -> that file; a git reference -> no token file.
    """
    ref = _clean_ref(spec)
    if "=" in ref:
        return None, "credential_ref 是 git 引用，不是 GitHub token 指针"
    looks_like_path = (ref and (os.sep in ref or "/" in ref
                                or ref.endswith(".env")
                                or Path(ref).expanduser().is_absolute()))
    if looks_like_path:
        return Path(ref).expanduser(), ""
    if project_dir is not None:
        return Path(project_dir) / f"{ref or spec.key}.env", ""
    from .github import credential

    try:
        return credential.project_file(ref or spec.key)
    except credential_ref.CredentialRefError as exc:
        return None, str(exc)


def project_token(spec: ProjectSpec, *, project_dir=None) -> str:
    """This project's own token - **never** the deployment's global one.

    Raises :class:`ProjectConfigError` when the pointer is absent or unreadable;
    falling back would answer with another account (#182 QA P0-2, applied to the
    child process).
    """
    path, problem = credential_path(spec, project_dir=project_dir)
    if path is None:
        raise ProjectConfigError(
            f"项目 {spec.key!r} 的凭据指针不可用：{problem}；拒绝回落全局 token")
    from .github import credential_file

    env_name = os.environ.get("SAFKC_GITHUB_TOKEN_ENV", "") or "GITHUB_TOKEN"
    value, file_problem = credential_file.probe(path, env_name)
    if not value:
        reason = file_problem or f"文件不存在：{path}"
        raise ProjectConfigError(
            f"项目 {spec.key!r} 的凭据读不出（{reason}）；"
            f"拒绝回落全局 token（会把别的项目的账号用在这个项目上）")
    return value


def _github_section(spec: ProjectSpec) -> dict:
    """The project's own ``github`` keys plus ``repo`` from the spec."""
    options = dict(spec.source_options or {})
    section = {key: value for key, value in options.items() if key in _GITHUB_KEYS}
    section["repo"] = spec.repo
    section.setdefault("source", "none")
    for pointer in _TOKEN_POINTERS:
        section.pop(pointer, None)
    return section


def build_child_config(spec: ProjectSpec, runtime_root, *,
                       base: dict | None = None) -> dict:
    """The validated config one headless project process runs with.

    ``base`` is the deployment layer to carry over. It is copied and every
    project-specific key is overwritten, so a ``base`` naming another repo or
    root cannot survive. Omitted, the public defaults are the base.
    """
    if not isinstance(spec, ProjectSpec):
        raise ProjectConfigError(f"需要 ProjectSpec，实际 {type(spec).__name__}")
    if spec.source_provider != DEFAULT_PROVIDER:
        raise ProjectConfigError(
            f"项目 {spec.key!r} 的 provider {spec.source_provider!r} 未实现")
    root = _absolute(runtime_root, "runtime_root")
    if base is not None and not isinstance(base, dict):
        raise ProjectConfigError("base 必须是配置对象")
    cfg = copy.deepcopy(base if base is not None else config_mod.DEFAULTS)

    cfg["state_dir"] = str(root)
    cfg.setdefault("paths", {})["state_dir"] = str(root)
    # The project's own checkout, declared; the workbench root is never derived
    # from it, and it is never derived from the workbench root.
    cfg["workspace_root"] = str(_absolute(spec.cwd, "spec.cwd"))
    # What this process may do comes from the spec, not from the carried-over
    # deployment layer: a spec that does not declare its mode is a watcher.
    if spec.mode in ("observe", "assist"):
        cfg["mode"] = spec.mode
    else:
        cfg["mode"] = str(cfg.get("mode") or "observe")
    merged = {**cfg.get("github", {}), **_github_section(spec)}
    for pointer in _TOKEN_POINTERS:
        merged.pop(pointer, None)
    cfg["github"] = merged

    engine = cfg.setdefault("engine", {})
    # Session lifecycle (bindings) is deployment-wide truth: PM binds from the
    # deployment config, so the stream they write is the stream a child must
    # read. When the deployment declares engine.session_events_path (a shared
    # stream), keep it and leave session_state_dir alone -- the resolver ranks
    # an explicit session_events_path below session_state_dir, so setting the
    # runtime root here would shadow the shared stream and the child's
    # live_bindings would rebuild from an empty local file (#47 2026-12-15:
    # review.unmatched, no Assignment ever created).
    explicit_events = str(engine.get("session_events_path") or "").strip()
    if not explicit_events:
        engine["session_state_dir"] = str(root)
    engine["project_allowlist"] = str(root / ALLOWLIST_NAME)
    # The listening legs belong to the control plane. A carried-over ``base``
    # must not smuggle one in: S1 would then refuse the start, and a section
    # whose only effect is a refusal is worse than an absent one.
    for section in ("readapi", "workbench_ui"):
        cfg.pop(section, None)
    # AT is a page served by the control plane. Written, not implied, so a
    # carried-over ``at_question_port`` cannot be read as a request.
    engine["at_service"] = "off"

    ref = _clean_ref(spec)
    provider = cfg.setdefault("sources", {}).setdefault(spec.source_provider, {})
    provider["options"] = {**dict(spec.source_options or {}),
                           "credential_ref": ref}
    cfg[PROCESS_META_KEY] = {"key": spec.key, "runtime_root": str(root),
                             "repo": spec.repo, "credential_ref": ref,
                             "agent_runtime": spec.agent_runtime}
    return config_mod.validate(cfg)


def allowlist_document(spec: ProjectSpec, *, mode: str = "observe") -> dict:
    """The single-project allowlist the child points at (validated).

    ``mode`` is deployment policy passed in; ``observe`` cannot write, so it is
    the default.
    """
    if mode not in ("observe", "assist"):
        raise ProjectConfigError(f"mode 只能是 observe/assist，实际 {mode!r}")
    entry: dict = {"repo": spec.repo, "mode": mode,
                   "cwd": str(_absolute(spec.cwd, "spec.cwd")),
                   "source": {"provider": spec.source_provider,
                              "options": dict(spec.source_options or {})}}
    for name, value in (
            ("at_mode", True if spec.at_mode else None),
            ("rules_root", str(spec.rules_root) if spec.rules_root else None),
            ("credential", _clean_ref(spec) or None),
            ("model_profile", spec.model_profile or None),
            ("agent_runtime", (spec.agent_runtime
                               if spec.agent_runtime != "kimi_code" else None)),
            ("issues", sorted(int(i) for i in spec.issues) or None),
            ("actions", sorted(str(a) for a in spec.actions) or None),
            ("roles", sorted(str(r) for r in spec.roles) or None),):
        if value:
            entry[name] = value
    from . import allowlist_validate

    try:
        return allowlist_validate.validate(
            {"schema_version": 1,
             "defaults": {"mode": mode, "creation_mode": "pm_created"},
             "projects": {spec.key: entry}})
    except ValueError as exc:
        raise ProjectConfigError(
            f"项目 {spec.key!r} 的 allowlist 条目不合法：{exc}") from None


def issue_source(spec: ProjectSpec, runtime_root, **kw):
    """This project's read side, via the registry only (P6-2)."""
    from .datasources.registry import project_source

    kw.setdefault("token_getter", lambda: project_token(spec))
    return project_source(spec, runtime_root, **kw)


def issue_writer(spec: ProjectSpec, **kw):
    """The write side, same provider as the reader."""
    from .datasources.registry import project_writer

    return project_writer(spec, **kw)



def spec_from_manifest(data) -> ProjectSpec:
    """A :class:`ProjectSpec` from JSON-shaped data (``--spec`` input).

    The manifest shape is :meth:`ProjectSpec.to_manifest`'s. Optional fields
    keep their dataclass defaults; ``repo`` must be ``owner/name``.
    """
    if not isinstance(data, dict):
        raise ProjectConfigError("--spec 的 JSON 必须是对象")
    unknown = sorted(set(data) - set(ProjectSpec.__dataclass_fields__))
    if unknown:
        raise ProjectConfigError(f"--spec 有不认识的字段 {unknown}")
    key = str(data.get("key") or "").strip()
    repo = str(data.get("repo") or "").strip()
    cwd_text = str(data.get("cwd") or "").strip()
    options = data.get("source_options") or {}
    if not isinstance(options, dict):
        raise ProjectConfigError("--spec 的 source_options 必须是对象")
    if not key or repo.count("/") != 1 or not cwd_text:
        raise ProjectConfigError("--spec 需要 key、owner/name 形式的 repo 与 cwd")
    rules = data.get("rules_root")
    mode = str(data.get("mode") or "observe")
    if mode not in ("observe", "assist"):
        raise ProjectConfigError(f"--spec 的 mode 只能是 observe/assist，实际 {mode!r}")
    try:
        return ProjectSpec(
            key=key, repo=repo, cwd=Path(cwd_text).expanduser(),
            rules_root=Path(str(rules)).expanduser() if rules not in (None, "") else None,
            source_provider=str(data.get("source_provider") or DEFAULT_PROVIDER),
            source_options=dict(options),
            credential_ref=str(data.get("credential_ref") or ""),
            model_profile=str(data.get("model_profile") or ""),
            agent_runtime=str(data.get("agent_runtime") or "kimi_code"),
            at_mode=bool(data.get("at_mode", False)),
            mode=mode,
            issues=tuple(int(i) for i in (data.get("issues") or ())),
            actions=tuple(str(a) for a in (data.get("actions") or ())),
            roles=tuple(str(r) for r in (data.get("roles") or ())))
    except ProjectSpecError as exc:
        raise ProjectConfigError(str(exc)) from None


def redacted_config(cfg: dict) -> dict:
    """The printable view: pointers by name, no token path or value."""
    out = copy.deepcopy(cfg)
    github = out.get("github")
    if isinstance(github, dict):
        for pointer in _TOKEN_POINTERS:
            github.pop(pointer, None)
    return out


def _read_json(path: str) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProjectConfigError(f"读不出 {path}（{exc}）") from None


def _spec_from_args(args, ap):
    """The one spec named by ``--spec`` or ``--allowlist``."""
    if args.spec:
        return spec_from_manifest(_read_json(args.spec))
    if not args.key:
        ap.error("--allowlist 需要 --key")
    from . import project_spec

    specs = project_spec.specs_from_allowlist(
        _read_json(args.allowlist), workbench_root=args.workbench_root)
    if args.key not in specs:
        raise ProjectConfigError(
            f"--key {args.key!r} 不在 allowlist 里：{sorted(specs)}")
    return specs[args.key]


def main(argv=None) -> int:
    """``python -m super_agent.project_process``: print the config, change nothing."""
    import argparse
    import sys

    ap = argparse.ArgumentParser(prog="super_agent.project_process")
    ap.add_argument("--runtime-root", required=True,
                    help="this project's runtime root (projects/<key>/runtime); "
                         "no directory is created")
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--spec", help="a ProjectSpec manifest (JSON file)")
    source.add_argument("--allowlist", help="an allowlist file to pick --key from")
    ap.add_argument("--key", help="project key inside --allowlist")
    ap.add_argument("--workbench-root", default=None,
                    help="anchor for a relative rules_root")
    ap.add_argument("--base", default=None,
                    help="deployment config carried into the child (JSON file)")
    ap.add_argument("--mode", default="observe", choices=["observe", "assist"])
    ap.add_argument("--print-config", action="store_true",
                    help="print the redacted config (the only action)")
    args = ap.parse_args(argv)
    if not args.print_config:
        ap.error("只支持 --print-config：本命令不起进程、不建目录")

    try:
        spec = _spec_from_args(args, ap)
        base = _read_json(args.base) if args.base else None
        cfg = build_child_config(spec, args.runtime_root, base=base)
        document = allowlist_document(spec, mode=args.mode)
    except (ProjectConfigError, ProjectSpecError) as exc:
        print(f"拒绝：{exc}", file=sys.stderr)
        return 2
    view = redacted_config(cfg)
    view[PROCESS_META_KEY]["allowlist"] = document
    print(json.dumps(view, ensure_ascii=False, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "ALLOWLIST_NAME",
    "PROCESS_META_KEY",
    "ProjectConfigError",
    "allowlist_document",
    "build_child_config",
    "credential_path",
    "issue_source",
    "issue_writer",
    "main",
    "project_token",
    "redacted_config",
    "spec_from_manifest",
]
