"""Turning a plan into a response body, with this page's secrets masked (#151, #182).

Why this module exists
----------------------
The configuration page has two audiences for one object: ``apply`` needs the plan
as the transaction's input, and a browser needs the plan as a body. The only
difference between them is what must not be printed, and that difference is a rule
of its own — a rule this module holds in one place so a new write cannot pick the
wrong exit.

Three facts decide what is removed, and each came from a measured failure:

* **the password hash** (#176) is masked in a preview, not in the plan: masking the
  plan would write the mask.
* **project credential bytes** (#182) reach ``apply`` and are stripped from the
  preview only. The first version stripped them in the plan as well, and the apply
  then wrote ``{}`` over the credential file.
* **a plan's own fields and its evidence** are flattened into one body, because a
  reader should not have to know which half a fact came from.

Nothing here writes, reads a file, or knows an operation name.
"""
from __future__ import annotations

import json
from pathlib import Path

#: Fields whose value must never appear in a **response** (#176). A hash is not
#: the password, but a preview body that printed it would hand anyone who sees a
#: screenshot a value to attack offline.
MASKED_PATHS = ("workbench_ui.password_hash",)

#: What a masked value reads as, and what a page prints instead of one.
MASK = "（已脱敏：只写哈希，不回显）"

#: Evidence keys that carry bytes to be written rather than facts about a plan.
CREDENTIAL_BYTES_KEY = "credential_files"


def is_credential_plan(made: dict) -> bool:
    """Whether this plan writes a credential instead of a JSON document.

    The planner's own fields live in ``made["evidence"]`` — ``plan()`` keeps the
    two layers apart. The first version of #182 checked ``made`` itself, so the
    branch never fired and a plan fell through to reading a ``.env`` file as JSON.
    """
    extra = made.get("evidence") or {}
    return bool(extra.get(CREDENTIAL_BYTES_KEY) or extra.get("delete_path"))


def public(made: dict) -> dict:
    """The plan as one response body: its fields plus the planner's own.

    The planner's evidence (``appended``, ``conflicts``, ``in_flight`` …) is
    **flattened beside** the plan's fields, never nested under a second
    ``evidence`` key: an apply reads the same object a preview printed.
    """
    body = {
        "target": made["target"],
        "path": made["path"],
        "restart": made["restart"],
        "rows": mask_rows(made["rows"]),
        "summary": made["summary"],
        "revision_before": made["revision_before"],
        "revision_after": made["revision_after"],
        "document": made["document"],
        "append": bool(made.get("append")),
        "append_text": made.get("append_text") or "",
        "warnings": list(made.get("warnings") or []),
    }
    for key, value in (made.get("evidence") or {}).items():
        body.setdefault(key, value)
    return body


def safe_body(body: dict) -> dict:
    """A response body with internal absolute paths removed.

    ``target`` stays a safe label (``engine`` / root-relative /
    ``external:engine``); every file entry is named by its ``rel`` label.
    """
    out = dict(body or {})
    out.pop("abs_path", None)
    for key, value in list(out.items()):
        if str(key).startswith("_") or key == "abs_path":
            out.pop(key, None)
    for key in ("extra_files", "rules_files", "credential_files"):
        items = out.get(key)
        if isinstance(items, list):
            out[key] = [_safe_file(item) for item in items]
    for key in ("extra_files", "rules_files"):
        items = out.get(key)
        if isinstance(items, list):
            out[key] = [_drop_bytes(item) for item in items]
    if out.get("target"):
        out["path"] = out["target"]
    return out


def _safe_file(item):
    if not isinstance(item, dict):
        return item
    out = dict(item)
    out.pop("path", None)
    if item.get("rel"):
        out["path"] = item["rel"]
    return out


def sanitize_paths(value, mapping, *, root=None):
    """Replace external absolute path strings with safe labels in a response."""
    pairs = []
    for item in mapping or []:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            pairs.append((str(item[0]), str(item[1])))
    pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
    if not pairs:
        return value

    def whole(text: str) -> str:
        for path, label in pairs:
            for variant in (path, path.replace("\\", "/"), path.replace("/", "\\")):
                if variant and variant in text:
                    return text.replace(variant, label)
        try:
            if text and Path(text).is_absolute():
                if root is not None:
                    Path(text).resolve().relative_to(Path(root).resolve())
                    return text
                return "external:path"
        except (ValueError, OSError):
            return "external:path"
        return text

    def walk(node):
        if isinstance(node, str):
            return whole(node)
        if isinstance(node, dict):
            return {key: (val if key in ("abs_path", "path", "rel")
                          or str(key).startswith("_")
                          else walk(val)) for key, val in node.items()}
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    return walk(value)


def _drop_bytes(item):
    if not isinstance(item, dict):
        return item
    out = {key: value for key, value in item.items()
           if key not in ("text", "data")}
    return out


def redact_preview(made: dict) -> dict:
    """Hide a masked field's value in the **response**, keeping it in the plan.

    ``apply`` writes the document this plan carries, so the value must stay in
    it; what must not leave the process is the body a browser or a screenshot
    sees. A copy of ``evidence`` is made rather than edited in place so the object
    the caller already holds keeps its own answer.
    """
    evidence = dict(made.get("evidence") or {})
    if "document" in evidence:
        evidence["document"] = _mask(evidence["document"])
    if evidence.get("rows"):
        evidence["rows"] = mask_rows(evidence["rows"])
    return {**made, "evidence": evidence}


def strip_credential_bytes(made: dict) -> dict:
    """The plan minus the bytes it will write (#182 判据 2).

    ``credential_files`` carries ``GITHUB_TOKEN=<value>``: it has to reach
    ``apply`` — that is what gets written — but a preview is a response a browser
    renders. Removing it here, on the response copy only, keeps 「值永不进响应」
    true without breaking the write.
    """
    evidence = dict(made.get("evidence") or {})
    evidence.pop(CREDENTIAL_BYTES_KEY, None)
    return {**made, "evidence": evidence}


def mask_rows(rows: list) -> list:
    """The diff rows with a masked field's before/after replaced.

    A row's ``after`` is the new hash and its ``before`` the old one; both are
    replaced, because 「改过密码」 is the fact an operator needs and the values are
    an offline attack surface.
    """
    out = []
    for row in rows or []:
        if isinstance(row, dict) and row.get("path") in MASKED_PATHS:
            out.append({**row, "before": MASK, "after": MASK})
        else:
            out.append(row)
    return out


def _mask(value):
    """``value`` with every masked dotted path replaced. A copy, never in place."""
    if not isinstance(value, dict):
        return value
    out = json.loads(json.dumps(value))
    for dotted in MASKED_PATHS:
        section, _, leaf = dotted.partition(".")
        node = out.get(section)
        if isinstance(node, dict) and leaf in node:
            node[leaf] = MASK
    return out


__all__ = ["CREDENTIAL_BYTES_KEY", "MASK", "MASKED_PATHS", "is_credential_plan",
           "mask_rows", "public", "redact_preview", "safe_body",
           "sanitize_paths", "strip_credential_bytes"]
