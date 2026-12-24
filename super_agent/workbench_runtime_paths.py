"""Resolved runtime/state roots and the controlled import/staging directories.

The runtime root is the one the engine actually runs with: ``--state-dir`` when
given, else the effective ``state_dir`` from the deployment's documents. Upload
staging and ``maintenance.lock`` both derive from it, never from a hardcoded
``data/``.
"""
from __future__ import annotations

import os
from pathlib import Path

STAGING_DIR_NAME = "config-import-staging"
DEFAULT_IMPORT_ROOTS = ("backups", "incoming")


def _anchored(raw, root) -> Path | None:
    text = str(raw or "").strip()
    if not text:
        return None
    path = Path(os.path.expanduser(text))
    return path if path.is_absolute() else Path(root) / path


def state_root(root, doc: dict | None = None, *, engine_doc: dict | None = None,
               engine_ctx: dict | None = None, override=None) -> Path:
    """Resolve the runtime root for ``root``'s deployment.

    Precedence matches the launcher: explicit override (``--state-dir`` or
    ``store.root``), then agent ``paths.engine_state_dir``/``paths.state_dir``,
    then engine ``state_dir``/``paths.state_dir``, then ``<root>/data``.
    """
    if override:
        return Path(os.path.expanduser(str(override))).resolve()
    doc = doc if isinstance(doc, dict) else {}
    paths = doc.get("paths") if isinstance(doc.get("paths"), dict) else {}
    for key in ("engine_state_dir", "state_dir"):
        found = _anchored(paths.get(key), root)
        if found is not None:
            return found.resolve()
    if engine_doc is None and isinstance(engine_ctx, dict):
        engine_doc = engine_ctx.get("document")
    engine_doc = engine_doc if isinstance(engine_doc, dict) else {}
    epaths = engine_doc.get("paths") if isinstance(engine_doc.get("paths"), dict) else {}
    for raw in (engine_doc.get("state_dir"), epaths.get("state_dir")):
        found = _anchored(raw, root)
        if found is not None:
            return found.resolve()
    return (Path(root) / "data").resolve()


def staging_dir(root, doc: dict | None = None, *, runtime_root=None,
                engine_ctx: dict | None = None) -> Path:
    """Controlled upload-staging directory under the resolved runtime root."""
    base = Path(runtime_root) if runtime_root else state_root(
        root, doc, engine_ctx=engine_ctx)
    return base / STAGING_DIR_NAME


def ensure_private_dir(path) -> Path:
    """Create a directory ``0700`` and confirm it is a real directory."""
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(target, 0o700)
    except (OSError, NotImplementedError):
        pass
    return target


def restrict_file(path) -> None:
    try:
        os.chmod(path, 0o600)
    except (OSError, NotImplementedError):
        pass


def import_roots(root, configured=None, *, env=None) -> list[Path]:
    """Allowed on-disk package roots: declared, else ``backups`` + ``incoming``."""
    base = Path(root).resolve()
    raw = configured
    if raw is None:
        source = os.environ if env is None else env
        text = str(source.get("SAFKC_CONFIG_IMPORT_ROOTS") or "")
        raw = [item.strip() for item in text.split(os.pathsep) if item.strip()] \
            if text else list(DEFAULT_IMPORT_ROOTS)
    roots = []
    for item in raw or ():
        path = Path(os.path.expanduser(str(item)))
        path = path if path.is_absolute() else base / path
        roots.append(path.resolve())
    return roots


def disk_package(root, label: str, *, configured=None, env=None) -> tuple[Path | None, str]:
    """Resolve a package below an allowed import root; refuse everything else."""
    base = Path(root).resolve()
    text = str(label or "").replace("\\", "/").strip()
    if not text or "\x00" in text:
        return None, "包路径为空或非法"
    candidate = Path(text)
    roots = import_roots(base, configured, env=env)
    attempts = []
    for allow in roots:
        if candidate.is_absolute():
            attempts.append((allow, candidate))
        else:
            attempts.append((allow, base / candidate))
            attempts.append((allow, allow / candidate))
            name = candidate.parts[0] if candidate.parts else ""
            if name == allow.name and len(candidate.parts) > 1:
                attempts.append((allow, allow.joinpath(*candidate.parts[1:])))
    for allow, target in attempts:
        try:
            resolved = target.resolve()
        except (OSError, ValueError):
            continue
        try:
            rel = resolved.relative_to(allow)
        except ValueError:
            continue
        if resolved.is_file():
            return resolved, ""
        return None, f"允许根内没有这个文件：{allow.name}/{rel.as_posix()}"
    label_text = candidate.name if candidate.name else "包"
    return None, f"只允许 import roots 内的包（{label_text}）：拒绝任意本机路径"


def list_packages(root, *, configured=None, env=None) -> list[dict]:
    """List package files under the allowed import roots with safe labels."""
    base = Path(root).resolve()
    out = []
    for allow in import_roots(base, configured, env=env):
        if not allow.is_dir():
            continue
        for path in sorted(allow.iterdir()):
            if not path.is_file() or path.is_symlink():
                continue
            try:
                rel = path.resolve().relative_to(base)
                label = rel.as_posix()
            except (ValueError, OSError):
                label = f"{allow.name}/{path.name}"
            out.append({"label": label, "name": path.name,
                        "bytes": path.stat().st_size})
    return out

__all__ = ["DEFAULT_IMPORT_ROOTS", "STAGING_DIR_NAME", "disk_package",
           "ensure_private_dir", "import_roots", "list_packages", "restrict_file",
           "staging_dir", "state_root"]
