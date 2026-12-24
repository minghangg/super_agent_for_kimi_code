"""Controlled upload/download, staging and import-root resolution (V4 §6.3)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path

from . import workbench_runtime_paths as runtime_paths

MAX_FILES = 4
MAX_FIELDS = 96
MAX_FILE_BYTES = 4 * 1024 * 1024
MAX_TOTAL_BYTES = MAX_FILE_BYTES + 64 * 1024
MAX_FIELD_BYTES = 4 * 1024 * 1024
STALE_SECONDS = 24 * 3600
_ID_RE = re.compile(r"^[0-9a-f]{16}$")


class UploadError(RuntimeError):
    """A refused upload request: ``(status, code, detail)``."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail


def _refuse(handler, status: int, code: str, detail: str):
    from . import workbench_ui_write as write_mod

    write_mod.drain_body(handler)
    raise UploadError(status, code, detail)


def _boundary(ctype: str) -> str:
    low = str(ctype or "").lower()
    if not low.startswith("multipart/form-data"):
        return ""
    for part in str(ctype).split(";"):
        key, _, value = part.partition("=")
        if key.strip().lower() == "boundary":
            return value.strip().strip('"')
    return ""


def _disposition(value: str) -> dict:
    out = {}
    for piece in str(value or "").split(";"):
        key, sep, raw = piece.partition("=")
        if not sep:
            continue
        out[key.strip().lower()] = raw.strip().strip('"')
    return out


def read_multipart(handler, *, max_total: int = MAX_TOTAL_BYTES) -> tuple[dict, list[dict]]:
    """Parse ``multipart/form-data`` with the standard library only."""
    boundary = _boundary(handler.headers.get("Content-Type") or "")
    if not boundary:
        _refuse(handler, 415, "content_type",
                "上传必须使用 Content-Type: multipart/form-data; boundary=...")
    raw_len = str(handler.headers.get("Content-Length") or "").strip()
    try:
        length = int(raw_len)
    except ValueError:
        _refuse(handler, 411, "length_required", "上传必须带 Content-Length")
    if length < 0 or length > max_total:
        _refuse(handler, 413, "body_too_large",
                f"上传总大小上限 {max_total} 字节，实际声明 {length}")
    raw = handler.rfile.read(length) if length else b""
    if len(raw) != length:
        raise UploadError(400, "body_truncated",
                          f"上传声明 {length} 字节，实到 {len(raw)} 字节")
    if len(raw) > max_total:
        raise UploadError(413, "body_too_large",
                          f"上传总大小超过上限 {max_total}")
    marker = b"--" + boundary.encode("ascii", "replace")
    fields: dict[str, list[str]] = {}
    files: list[dict] = []
    total = 0
    for chunk in raw.split(marker)[1:]:
        if chunk.startswith(b"--"):
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        if chunk.endswith(b"\r\n"):
            chunk = chunk[:-2]
        head, sep, content = chunk.partition(b"\r\n\r\n")
        if not sep:
            raise UploadError(400, "bad_multipart", "multipart 段落缺少头部/正文分隔")
        headers: dict[str, str] = {}
        for line in head.decode("utf-8", "replace").split("\r\n"):
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        disp = _disposition(headers.get("content-disposition", ""))
        name = disp.get("name", "")
        if not name:
            raise UploadError(400, "bad_multipart", "multipart 字段缺少 name")
        if len(fields) + len(files) >= MAX_FIELDS + MAX_FILES:
            raise UploadError(413, "too_many_parts", "multipart 段落数超过上限")
        total += len(content)
        if total > max_total:
            raise UploadError(413, "body_too_large",
                              f"multipart 正文累计超过上限 {max_total}")
        if "filename" in disp:
            if len(files) >= MAX_FILES:
                raise UploadError(413, "too_many_files",
                                  f"上传文件数超过上限 {MAX_FILES}")
            if len(content) > MAX_FILE_BYTES:
                raise UploadError(413, "file_too_large",
                                  f"单文件上限 {MAX_FILE_BYTES} 字节，实际 {len(content)}")
            files.append({"name": name, "filename": disp.get("filename") or "upload",
                          "content_type": headers.get("content-type", ""),
                          "bytes": content})
            continue
        if len(content) > MAX_FIELD_BYTES:
            raise UploadError(413, "field_too_large",
                              f"表单字段 {name} 超过上限 {MAX_FIELD_BYTES} 字节")
        fields.setdefault(name, []).append(content.decode("utf-8", "replace"))
    if len(fields) > MAX_FIELDS:
        raise UploadError(413, "too_many_fields", f"表单字段数超过上限 {MAX_FIELDS}")
    return fields, files


def _payload_sensitive(kind: str, data, raw: bytes) -> bool:
    if kind != "config":
        return False
    if isinstance(data, dict):
        if data.get("include_sensitive") is True or data.get("auth"):
            return True
        for member in data.get("members") or []:
            if isinstance(member, dict) and member.get("sensitive"):
                return True
        files = data.get("files")
        if isinstance(files, dict) and "workbench_ui.password_hash" in raw.decode(
                "utf-8", "replace"):
            return True
    return False


def _validate_upload(kind: str, content: bytes):
    if kind == "ledger":
        text = content.decode("utf-8", "replace")
        if not text.strip():
            return None, "台账上传内容为空"
        return None, ""
    try:
        data = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return None, f"上传文件不是合法 JSON：{type(exc).__name__}"
    if not isinstance(data, dict):
        return None, "上传文件顶层应是 JSON 对象"
    if kind == "rules" and not isinstance(data.get("rules", data), dict):
        return None, "rules 上传文件应是 {层: {文件: 正文}} 对象"
    return data, ""


def staging_root(root, doc=None, *, runtime_root=None, engine_ctx=None) -> Path:
    return runtime_paths.staging_dir(root, doc, runtime_root=runtime_root,
                                     engine_ctx=engine_ctx)


def cleanup_upload(root, doc=None, upload_id=None, *, runtime_root=None) -> bool:
    if not _ID_RE.match(str(upload_id or "")):
        return False
    base = staging_root(root, doc, runtime_root=runtime_root)
    target = (base / str(upload_id)).resolve()
    try:
        target.relative_to(base.resolve())
    except (ValueError, OSError):
        return False
    removed = False
    for name in ("payload.bin", "meta.json"):
        try:
            (target / name).unlink()
            removed = True
        except OSError:
            pass
    try:
        target.rmdir()
    except OSError:
        pass
    return removed


def cleanup_stale(root, doc=None, *, runtime_root=None, now=None,
                  max_age_s: float = STALE_SECONDS,
                  active_ids=None) -> list[str]:
    """Remove controlled staging entries older than 24h (never arbitrary paths)."""
    base = staging_root(root, doc, runtime_root=runtime_root)
    if not base.is_dir():
        return []
    moment = time.time() if now is None else float(now)
    active = set(active_ids or ())
    removed = []
    for entry in sorted(base.iterdir()):
        if entry.is_symlink() or not entry.is_dir() or not _ID_RE.match(entry.name):
            continue
        if entry.name in active:
            continue
        try:
            meta = json.loads((entry / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict) or meta.get("upload_id") != entry.name:
            continue
        created = meta.get("created_at")
        stamp = float(created) if isinstance(created, (int, float)) else entry.stat().st_mtime
        if moment - stamp < float(max_age_s):
            continue
        if cleanup_upload(root, doc, entry.name, runtime_root=runtime_root):
            removed.append(entry.name)
    return removed


def startup_cleanup(root, *, runtime_root=None, now=None) -> list[str]:
    """Clean stale staging for the deployment's resolved runtime root at startup."""
    try:
        from . import workbench_ui_config as config_mod

        doc, _problem = config_mod.document(Path(root) / "config" / "agent.json")
    except Exception:  # noqa: BLE001  an unreadable doc falls back to <root>/data
        doc = {}
    return cleanup_stale(root, doc if isinstance(doc, dict) else {},
                         runtime_root=runtime_root, now=now)


def stage_upload(root, doc, kind: str, filename: str, content: bytes, *,
                 runtime_root=None, now=None) -> tuple[dict | None, str]:
    """Store one upload under the resolved runtime root with 0700/0600 modes."""
    kind = str(kind or "").strip().lower()
    if kind not in ("config", "ledger", "rules"):
        return None, f"不支持的导入类型 {kind!r}（可用：config、ledger、rules）"
    if not isinstance(content, (bytes, bytearray)) or not content:
        return None, "上传文件为空"
    if len(content) > MAX_FILE_BYTES:
        return None, f"单文件上限 {MAX_FILE_BYTES} 字节，实际 {len(content)}"
    data, problem = _validate_upload(kind, bytes(content))
    if problem:
        return None, problem
    cleanup_stale(root, doc, runtime_root=runtime_root, now=now)
    base = runtime_paths.ensure_private_dir(staging_root(root, doc,
                                                         runtime_root=runtime_root))
    upload_id = secrets.token_hex(8)
    folder = base / upload_id
    folder.mkdir(mode=0o700)
    try:
        os.chmod(folder, 0o700)
    except (OSError, NotImplementedError):
        pass
    moment = time.time() if now is None else float(now)
    label = Path(str(filename or "upload")).name[:120] or "upload"
    meta = {"upload_id": upload_id, "kind": kind, "label": label,
            "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest(),
            "created_at": moment,
            "sensitive": _payload_sensitive(kind, data, bytes(content))}
    try:
        payload_path = folder / "payload.bin"
        payload_path.write_bytes(bytes(content))
        runtime_paths.restrict_file(payload_path)
        meta_path = folder / "meta.json"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, sort_keys=True)
                             + "\n", encoding="utf-8")
        runtime_paths.restrict_file(meta_path)
    except OSError as exc:
        cleanup_upload(root, doc, upload_id, runtime_root=runtime_root)
        return None, f"暂存写入失败：{type(exc).__name__}: {exc}"
    return meta, ""


def load_upload(root, doc, upload_id: str, *, runtime_root=None):
    """``(meta, bytes, "")`` or ``(None, None, reason)``; verifies hash/size."""
    if not _ID_RE.match(str(upload_id or "")):
        return None, None, "upload_id 非法"
    base = staging_root(root, doc, runtime_root=runtime_root)
    folder = (base / str(upload_id)).resolve()
    try:
        folder.relative_to(base.resolve())
    except (ValueError, OSError):
        return None, None, "upload_id 不在受控暂存目录内"
    try:
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        content = (folder / "payload.bin").read_bytes()
    except (OSError, ValueError):
        return None, None, f"找不到或读不出暂存上传 {upload_id}"
    if not isinstance(meta, dict) or meta.get("upload_id") != upload_id:
        return None, None, "暂存元数据不符"
    if len(content) != meta.get("bytes") or \
            hashlib.sha256(content).hexdigest() != meta.get("sha256"):
        return None, None, "暂存内容与登记哈希不符"
    return meta, content, ""




__all__ = ["MAX_FIELDS", "MAX_FILES", "MAX_FILE_BYTES", "MAX_TOTAL_BYTES",
           "STALE_SECONDS", "UploadError", "cleanup_stale", "cleanup_upload",
           "load_upload", "read_multipart", "stage_upload", "staging_root",
           "startup_cleanup"]
