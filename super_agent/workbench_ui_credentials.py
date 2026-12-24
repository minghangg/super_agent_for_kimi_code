"""Per-project credential status for the configuration page: masks only (#182).

Why this module exists
----------------------
#182 asks the page to show **which** projects have their own GitHub credential and
which fall back to the global one, and forbids showing the value. That is a small
read with a hard rule attached, so it lives on its own rather than being appended
to :mod:`super_agent.workbench_ui_config_view` — a module already at the size
target, and one whose subject is "what this deployment is", not "what each
project's credential is".

Two rules, both from the issue:

* **the value never leaves the process**: :func:`rows` reads a token only to
  compute its last four characters and returns a mask;
* **"unset" and "unreadable" are different rows**: a project whose credential
  directory cannot be resolved says so, instead of reading like a project that
  simply inherits the global credential.

Nothing here writes. A change goes through
``project_credential_set`` / ``project_credential_clear``.
"""
from __future__ import annotations

import html
from pathlib import Path


def rows(root, projects, doc=None) -> dict:
    """``{"ok", "problem", "rows"}``: one row per project, mask and path only."""
    if doc is None:
        from . import workbench_ui_config

        doc, _problem = workbench_ui_config.document(
            Path(root) / "config" / "agent.json")
    entries = []
    problems = []
    for name in sorted(str(x or "").strip() for x in (projects or [])):
        if not name:
            continue
        entry = _one(root, name, doc)
        if entry.get("problem"):
            problems.append(f"{name}: {entry['problem']}")
        entries.append(entry)
    return {"ok": not problems, "problem": "；".join(problems), "rows": entries,
            "note": "只显示掩码尾 4 位；值在 auth/projects/<项目键>.env，页面不回显"}


def _one(root, name: str, doc=None) -> dict:
    from .github import credential as credential_mod
    from . import workbench_config_credential as writer

    path = writer.project_file(root, doc or {}, name)
    env_name = str(((doc or {}).get("github") or {}).get("token_env")
                   or "GITHUB_TOKEN")
    found, problem = credential_mod.probe(path, env_name) if path.is_file() \
        else ("", "")
    try:
        label = Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        label = str(path)
    row = {"project": name, "configured": bool(found),
           "mask": credential_mod.mask(found), "path": label,
           "problem": problem or "", "fallback": ""}
    if not row["problem"] and not row["configured"]:
        env_file, env_name = _global_sources(doc)
        row["fallback"] = f"{env_file or '未配置 github.token_file'} → ${env_name}"
    return row


def _global_sources(doc=None) -> tuple[str, str]:
    """Where a project without its own credential would read from (never the value)."""
    github = (doc.get("github") or {}) if isinstance(doc, dict) else {}
    if github.get("token_env") or github.get("token_file"):
        file_text = str(github.get("token_file") or "")
        env_name = str(github.get("token_env") or "GITHUB_TOKEN")
        return (str(Path(file_text).name) if file_text else ""), env_name
    from . import agent_config

    env_name, env_file = agent_config.token_source()
    return (str(Path(env_file).name) if env_file else ""), env_name


def _state_word(row: dict) -> str:
    """「已配置」／「未配置」／「文件在但无效」——三态，不是两态。

    A row whose file exists but carries no usable credential is **not** "未配置":
    the operator did configure something, and saying "not configured" beside a path
    that exists is the sentence that made #182 QA r2's finding invisible.
    """
    if row["configured"]:
        return "已配置"
    return "文件在但无效" if row["problem"] else "未配置"


def directory_label(root, doc=None) -> str:
    """The credential directory as the page should name it (relative, no deployment path)."""
    from . import workbench_config_credential as writer

    try:
        base = writer.project_dir(root, doc or {})
    except (OSError, ValueError) as exc:
        return f"无法确定（{exc}）"
    try:
        return Path(base).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return str(base)


def git_references(rows) -> list[dict]:
    """The declared ``credentials.git`` references, one row per project (#182 第 3 项).

    Read from the **project rows the page already loaded**, so this adds no second
    read of the deployment's project truth. Only references appear: a helper name
    or a key **path**, never key material — the schema refuses material on the way
    in, and this view never opens a file.

    A row that carries no ``git`` block is absent rather than blank: "this project
    says nothing about git" and "this project says it uses the default helper" are
    different statements, and only the second one is worth a row.
    """
    out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        block = ((row.get("credentials") or {}).get("git") or {})
        if not block:
            continue
        out.append({"project": str(row.get("name") or ""),
                    "helper": str(block.get("helper") or ""),
                    "ssh_key_path": str(block.get("ssh_key_path") or "")})
    return out


def section(root) -> dict:
    """Everything the page's A3 section shows, read in one place (#182)."""
    from . import workbench_ui_config

    doc, _problem = workbench_ui_config.document(
        Path(root) / "config" / "agent.json")
    listed = workbench_ui_config.projects(root, doc)
    names = [str(row.get("name") or "") for row in listed.get("rows") or []]
    out = rows(root, names, doc)
    out["directory"] = directory_label(root, doc)
    out["git"] = git_references(listed.get("rows") or [])
    return out


def render(data: dict, *, table, warnings) -> str:
    """The A3 section's markup: one row per project, mask or "falls back to global".

    The renderer is given the page's ``table`` and ``warnings`` helpers rather than
    importing them: a page module that imports a sibling page module is how two
    pages end up with two table styles.
    """
    body = ["<h2>项目凭据（A3，只读）</h2>"]
    if not data:
        body.append(warnings(["项目凭据状态不可读"], level="凭据"))
        return "".join(body)
    if data.get("problem"):
        body.append(warnings([data["problem"]], level="凭据"))
    rows_html = [[
        html.escape(r["project"]),
        _state_word(r),
        html.escape(r["mask"] or "—"),
        html.escape(r["fallback"]) if r["fallback"] else html.escape(r["path"] or "—"),
        html.escape(r["problem"] or "—"),
    ] for r in (data.get("rows") or [])]
    body.append(table(["项目", "状态", "掩码", "回落来源／路径", "问题"], rows_html,
                      caption="项目凭据", empty="项目表是空的"))
    body.append(f'<p class="hint">目录：{html.escape(data.get("directory") or "—")}；'
                f'{html.escape(data.get("note") or "")}</p>')
    if data.get("git"):
        body.append(table(
            ["项目", "git helper", "SSH key 路径"],
            [[html.escape(r["project"]), html.escape(r["helper"] or "—"),
              html.escape(r["ssh_key_path"] or "—")] for r in data["git"]],
            caption="git 引用（只登记，不代管私钥）", empty="没有声明 git 引用"))
    return "".join(body)


__all__ = ["directory_label", "git_references", "render", "rows", "section"]
