"""What a project's credential **reference** may say (#182).

Why this module exists
----------------------
Two very different places need the same rule, and neither may own it:

* :mod:`super_agent.github.credential` turns a project name into a file name, so it
  needs the key rule to refuse ``../x`` before a path is built;
* the allowlist schema validates a declared reference before it is saved, so it
  needs the same rule to refuse what the reader would refuse.

A copy in each is how "saved fine, unreadable later" happens. So the rule lives
here once, with no imports from either side.

Reference, not secret
---------------------
Everything in this module is a **name or a location**. Nothing here accepts, stores
or validates a credential value: the issue's boundary is 「不代管 SSH 私钥内容，只登记路径」,
and the cheapest way to keep that boundary is for the parser to have no field that
could hold a key.
"""
from __future__ import annotations

import re

#: A project key is a file-name stem: lower-case letters, digits, ``. _ -``, and
#: no leading separator. Anything else is refused by name rather than cleaned,
#: because cleaning maps ``a/b`` and ``a_b`` onto one file while the operator
#: believes two projects were configured.
KEY_RE = re.compile(r"[a-z0-9][a-z0-9._-]*\Z")

#: Fields a ``credentials.git`` block may carry. ``helper`` names a credential
#: helper (``manager-core``, ``store``); ``ssh_key_path`` is a **path to** a key
#: file. Both are references; neither may hold key material.
GIT_FIELDS = ("helper", "ssh_key_path")

#: Longest reference this module accepts. A credential helper name is tens of
#: characters and a path is a few hundred; a value past this is not a reference.
MAX_REF_LEN = 512

#: Substrings that mean the caller pasted key **material** into a reference field,
#: with the word to use when refusing. Checked because ``ssh_key_path`` reads like
#: a place to paste a key to a hurried operator, and a private key pasted into
#: ``allowlist.json`` is committed to git.
KEY_MATERIAL_MARKERS = (("PRIVATE KEY", "私钥块头"), ("\n", "换行"), ("\r", "回车"))


class CredentialRefError(ValueError):
    """A reference that cannot be used as written."""


def normalize(project: str) -> str:
    """The canonical key for ``project``; raises :class:`CredentialRefError`."""
    text = str(project or "").strip().lower()
    if not text:
        raise CredentialRefError("项目键为空：项目级凭据必须指名一个项目")
    if not KEY_RE.match(text):
        raise CredentialRefError(
            f"项目键 {project!r} 不合规：只允许小写字母、数字与 . _ -，"
            "且不能以分隔符开头（项目键要拼进文件名，不能含路径分隔符）")
    return text


def problem(project) -> str:
    """``""`` when ``project`` is a usable key, else the sentence saying why.

    The reporting twin of :func:`normalize`: a validator collects sentences, a
    path builder raises. Same rule, two shapes, one implementation.
    """
    try:
        normalize(project)
    except CredentialRefError as exc:
        return str(exc)
    return ""


def git_problem(block) -> str:
    """``""`` when a ``credentials.git`` block is a legal **reference**, else why not.

    ``None`` (absent) is legal: a project that configures nothing inherits. An
    empty object is legal too — it declares "use the default helper" explicitly,
    which is a different statement from "say nothing" and costs nothing to allow.
    """
    if block is None:
        return ""
    if not isinstance(block, dict):
        return "credentials.git 应是对象（helper／ssh_key_path）"
    unknown = sorted(set(block) - set(GIT_FIELDS))
    if unknown:
        return (f"credentials.git 有不认识的字段 {unknown}；"
                f"只接受 {list(GIT_FIELDS)}（这里只登记引用，不存私钥内容）")
    for name in GIT_FIELDS:
        raw = block.get(name)
        if raw is None:
            continue
        if not isinstance(raw, str):
            return f"credentials.git.{name} 应是字符串，实际是 {type(raw).__name__}"
        text = raw.strip()
        if not text:
            return f"credentials.git.{name} 为空：要继承就不要写这个字段"
        if len(text) > MAX_REF_LEN:
            return (f"credentials.git.{name} 长 {len(text)} 字符，超过 "
                    f"{MAX_REF_LEN}：这不是一个引用")
        for marker, label in KEY_MATERIAL_MARKERS:
            if marker in text:
                return (f"credentials.git.{name} 含{label}：这里只登记路径／helper 名，"
                        "私钥内容不进 allowlist")
    return ""


def git_reference(block) -> dict:
    """The normalised reference: ``{"helper": ..., "ssh_key_path": ...}``, blanks dropped.

    Strips surrounding blanks and drops empty values, so an entry saved with
    ``"helper": "  "`` reads back as "not configured" instead of naming a helper
    that does not exist.
    """
    out: dict = {}
    for name in GIT_FIELDS:
        raw = (block or {}).get(name) if isinstance(block, dict) else None
        text = str(raw).strip() if isinstance(raw, str) else ""
        if text:
            out[name] = text
    return out


__all__ = [
    "GIT_FIELDS",
    "KEY_MATERIAL_MARKERS",
    "KEY_RE",
    "MAX_REF_LEN",
    "CredentialRefError",
    "git_problem",
    "git_reference",
    "normalize",
    "problem",
]
