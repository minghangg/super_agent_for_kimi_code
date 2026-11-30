"""The workbench page: three read-only views, as plain HTML (#81 里程碑 3).

Why this module exists
----------------------
:mod:`super_agent.workbench_ui_view` answers; this module only *shows*. Splitting
them keeps the risky half (reading a deployment's files) free of markup, and the
markup free of decisions — every value here is rendered with
:func:`html.escape`, so a repository name or a warning string containing ``<``
cannot become a tag.

Three pages, per the裁决 (cid 7248269554, §4.1 read-only half):

* **总览** — root, revision, engine verdict, project rows, recent backups;
* **配置（脱敏）** — declared paths relative to the root, projects, model table;
* **备份／归档** — package manifests and the archive index's batches.

Deliberate absences, each one a decision rather than an omission:

* **no form that writes.** The one form here is a GET form for the access token,
  so the page can be opened without putting the token in a bookmarked URL;
* **no ``box-shadow``, no framework, no external asset.** One inline stylesheet
  with colour tokens, because a local page must render with the network down;
* **no absolute credential path.** The token line prints the *source* the service
  reported, which is already root-stripped.
"""
from __future__ import annotations

import html

from . import workbench_ui_registry as registry
from .workbench_ui_style import STYLE

#: Verdict * label * the one-line reading a person needs.
VERDICTS = {
    "healthy": ("正常", "进程活着、心跳新鲜、未降级"),
    "degraded": ("降级", "进程活着，但引擎自报 degraded：下一页会给出原因"),
    "stalled": ("心跳过期", "进程在，但 last_loop_at 超过 5 分钟：按 §8 视为僵死"),
    "dead": ("未运行", "pid 不响应，或没有可读的 health.json"),
}

_SHELL = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>{title} · safkc 工作台</title>
<style>{style}</style>
</head>
<body>
<a href="#content" class="skip-link">跳到主要内容</a>
<header class="bar">
<p class="eyebrow">safkc 工作台 · 只读</p>
<h1>{title}</h1>
{nav}
</header>
<main id="content" tabindex="-1">
{body}
</main>
<footer><p class="hint">本地只读页：GET 请求，不写配置、不启停进程、不提供任意文件读取。</p></footer>
</body>
</html>
"""


def _nav(here: str) -> str:
    """Nav bar from the registry; ``aria-current`` on the row named ``here``.

    The old form was one hand-written anchor per page whose placeholder was
    filled by a five-argument ``str.format`` call, so a page missing from that
    argument list raised ``KeyError`` at render time (#159 事实 1).
    """
    current = ' aria-current="page"'
    items = [f'<a href="{html.escape(path)}"{current if name == here else ""}>'
             f"{html.escape(title)}</a>" for path, title, name in registry.nav()]
    return '<nav aria-label="页面">\n' + "\n".join(items) + "\n</nav>"


def page(title: str, body: str, *, here: str = "") -> str:
    """Assemble one document; ``here`` marks the current nav item."""
    return _SHELL.format(title=html.escape(title), style=STYLE,
                         nav=_nav(here), body=body)


def table(headers: list[str], rows: list[list[str]], *, caption: str,
          empty: str) -> str:
    """One data table. ``caption`` is its accessible name, never a visual title.

    The caption is required rather than optional because ``<table>`` without one
    has no accessible name at all, and a page of four tables gives a screen
    reader four "table" announcements it cannot tell apart.
    """
    if not rows:
        return (f'<table><caption>{html.escape(caption)}</caption></table>'
                f'<p class="empty">{html.escape(empty)}</p>')
    head = "".join(f'<th scope="col">{html.escape(name)}</th>' for name in headers)
    body = []
    for row in rows:
        cells = "".join(f"<td>{cell}</td>" for cell in row)
        body.append(f"<tr>{cells}</tr>")
    return (f'<table><caption>{html.escape(caption)}</caption>'
            f'<thead><tr>{head}</tr></thead><tbody>'
            + "".join(body) + "</tbody></table>")


def kv(rows: list[tuple[str, str]]) -> str:
    items = "".join(
        f"<dt>{html.escape(name)}</dt><dd>{html.escape(str(value))}</dd>"
        for name, value in rows)
    return f'<dl class="kv">{items}</dl>'


def warnings(lines: list[str], *, level: str = "WARN") -> str:
    if not lines:
        return ""
    items = "".join(f"<li>{html.escape(line)}</li>" for line in lines)
    return (f'<section class="notices" aria-labelledby="warn-{level}">'
            f'<h2 id="warn-{level}">{html.escape(level)}</h2>'
            f'<ul>{items}</ul></section>')


def query_form(name: str, label: str, value, button: str) -> str:
    """A GET form that carries one question in the query string.

    GET because the page writes nothing and the token lives in the cookie
    (#151): a POST form could not send the CSRF header a write route requires,
    and this control has no write behind it at all. Shared by the timeline and
    the search page rather than written twice — the second copy is where the
    ``autocomplete="off"`` would go missing.
    """
    return ('<form method="get" action="" class="token">'
            f'<label for="{html.escape(name)}">{html.escape(label)}</label>'
            f'<input id="{html.escape(name)}" name="{html.escape(name)}" type="text" '
            f'autocomplete="off" value="{html.escape(str(value or ""))}">'
            f'<button type="submit">{html.escape(button)}</button></form>')


def _yes_no(value, yes: str = "是", no: str = "否") -> str:
    return html.escape(yes if value else no)


def human_bytes(value) -> str:
    """A byte count as ``1.2 MB`` / ``12.3 KB`` / ``60 字节``, or ``—`` when unknown.

    One implementation for every page that reports how much it read
    (``/events`` and ``/audit`` both print it, and the second copy is where the
    units would drift — QA 7292045188 P1-2). ``None`` and a non-number print
    ``—``: an unreadable size must not look like zero bytes.
    """
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "—"
    if size >= 1 << 20:
        return f"{size / (1 << 20):.1f} MB"
    if size >= 1 << 10:
        return f"{size / (1 << 10):.1f} KB"
    return f"{size:.0f} 字节"


# ------------------------------------------------------------------- overview
def render_overview(view: dict) -> str:
    if not view.get("ok"):
        return page("部署", _refusal(view), here="deployment")
    engine = view["engine"]
    label, reading = VERDICTS.get(str(engine.get("verdict")), ("未知", ""))
    rows = [
        ("工作台根", view["root"]),
        ("根的来源", view["root_source"]),
        ("配置", f'{view["config_rel"] or "(未配置)"}  revision={view["revision"] or "-"}'),
        ("schema_version", str(view.get("schema_version"))),
        ("引擎", f'{label} — {reading}'),
        ("引擎 pid", str(engine.get("pid") or "-")),
        ("模式", str(engine.get("mode") or "-")),
        ("最近一轮", str(engine.get("last_loop_at") or "-")),
        ("活动 Assignment", str(engine.get("active_assignments"))),
        ("代码提交", str(engine.get("code_commit") or "-")),
        ("凭据来源", (f'{view["credential"]["env"]} / {view["credential"]["file"]}'
                      f'（{"已配置" if view["credential"]["configured"] else "未配置"}）')),
    ]
    body = [warnings(view.get("warnings") or [])]
    if view.get("missing_dirs"):
        body.append(warnings([f"缺目录 {name}/" for name in view["missing_dirs"]],
                              level="缺目录"))
    body.append(kv(rows))
    projects = view["projects"]
    body.append("<h2>项目</h2>")
    body.append(_projecttable(projects))
    backups = view["backups"]
    body.append("<h2>最近备份</h2>")
    body.append(table(
        ["包", "时间", "方式", "文件", "字节", "清单"],
        [[html.escape(row["name"]), html.escape(row["created_at"]),
          html.escape(row["mode"]), str(row["files"]), str(row["bytes"]),
          _yes_no(row["manifest_ok"], "可读", row["problem"] or "不可读")]
         for row in backups["rows"]],
        caption="最近备份包", empty="还没有备份包（跑 cli backup create）"))
    archive = view["archive"]
    body.append(f'<p class="hint">归档批次：{archive["total"]} 个'
                + (f'（{html.escape(archive["problem"])}）' if archive.get("problem") else "")
                + "</p>")
    return page("部署", "".join(body), here="deployment")


def _projecttable(projects: dict) -> str:
    if not projects.get("ok"):
        return f'<p class="empty">{html.escape(projects.get("problem") or "")}</p>'
    rows = [[html.escape(row["name"]), html.escape(row["repo"]),
             html.escape(row["mode"]), html.escape(row["creation_mode"]),
             _yes_no(row["at_mode"]), str(row["issues"])]
            for row in projects["rows"]]
    note = ('<p class="hint">部署开关（enabled）由 M5 的 launcher 决定；'
            '本页只读列出 allowlist 已有字段，不发明开关。</p>')
    return table(["项目", "repo", "mode", "creation_mode", "at_mode", "issues"],
                  rows, caption="项目清单", empty="allowlist 里没有项目") + note


# --------------------------------------------------------------------- config
def _restart(restart: dict) -> str:
    """The restart block above the declarations (#147 item 21).

    Colour, a word, and the two facts: whether the document is newer than the
    process, and whether the process runs this checkout's ``HEAD``. The sentence
    is always present — the fact that no configuration edit takes effect without
    a restart does not depend on the snapshot being readable — and a missing
    snapshot adds 「无法判断」 instead of quietly reading as 「不用重启」.
    """
    notes = [str(note) for note in (restart.get("notes") or []) if str(note).strip()]
    level = "ok"
    if restart.get("restart_pending") is True:
        level = "warn"
    elif restart.get("restart_pending") is None or restart.get("known") is False:
        level = "unknown"
    if restart.get("commit_comparison") == "different":
        level = "warn" if level == "ok" else level
    cls, word = {"ok": ("state--ok", "正常"),
                 "warn": ("state--warn", "需要留意"),
                 "unknown": ("state--unknown", "无法判断")}[level]
    items = "".join(f"<li>{html.escape(note)}</li>" for note in notes) or "<li></li>"
    return (f'<section class="block {cls}" aria-labelledby="restart">'
            f'<h2 id="restart">重启后才能生效'
            f'<span class="state">（{word}）</span></h2>'
            f"<ul>{items}</ul></section>")


def render_config(view: dict) -> str:
    if not view.get("ok"):
        return page("配置（脱敏）", _refusal(view), here="config")
    body = [warnings(view.get("warnings") or [])]
    if view.get("document_problem"):
        body.append(warnings([view["document_problem"]], level="配置"))
    body.append("<h2>声明项</h2>")
    body.append(_restart(view.get("restart") or {}))
    body.append(kv([(name, value or "(未配置)") for name, value in view["fields"]]))
    body.append('<p class="hint">路径一律相对工作台根；token 只显示来源，不显示值。</p>')
    body.append("<h2>项目</h2>")
    body.append(_projecttable(view["projects"]))
    models = view["models"]
    body.append("<h2>模型表</h2>")
    body.append(kv([("声明文件", models["declared"] or "(未配置，用内置)")]))
    rows = [[html.escape(row["model"]), html.escape(row["effort"])]
            for row in (models["rotation"] or models["builtin"])]
    source = "文件 rotation" if models["rotation"] else "内置 rotation"
    body.append(f'<p class="hint">来源：{source}</p>')
    body.append(table(["model", "effort"], rows, caption="模型档位",
                       empty="没有模型档位"))
    if models["profiles"]:
        body.append('<p class="hint">已定义档位：'
                    + html.escape("、".join(models["profiles"])) + "</p>")
    return page("配置（脱敏）", "".join(body), here="config")


# ------------------------------------------------------------- backups/archive
def render_backups(view: dict) -> str:
    if not view.get("ok"):
        return page("备份／归档", _refusal(view), here="backups")
    body = [warnings(view.get("warnings") or [])]
    body.append(f'<p class="hint">目录：{html.escape(view["backups_dir"])}</p>')
    body.append("<h2>备份包</h2>")
    rows = []
    for row in view["packages"]:
        verify = (f'<a href="/api/backups/{html.escape(row["name"])}/verify.json">'
                  "校验此包</a>")
        rows.append([html.escape(row["name"]), html.escape(row["created_at"]),
                     html.escape(row["mode"]), str(row["files"]),
                     str(row["bytes"]), verify])
    body.append(table(["包", "时间", "方式", "文件", "字节", "操作"], rows,
                       caption="备份包", empty="还没有备份包"))
    archive = view["archive"]
    body.append("<h2>归档批次</h2>")
    if archive.get("problem"):
        body.append(warnings([archive["problem"]], level="归档索引"))
    rows = [[html.escape(str(row.get("archive_id") or "")),
             html.escape(str(row.get("kind") or "")),
             str(row.get("files")), str(row.get("bytes")),
             html.escape(str(row.get("created_at") or "")),
             html.escape((row.get("retention") or {}).get("policy") or "")]
            for row in archive["batches"]]
    body.append(table(["archive_id", "kind", "文件", "字节", "时间", "保留策略"],
                       rows, caption="归档批次", empty="还没有归档批次"))
    body.append('<p class="hint">校验是只读调用：读 manifest 并重算 hash，不修改包。</p>')
    return page("备份／归档", "".join(body), here="backups")


# ------------------------------------------------------------ token and errors
def render_token_form(message: str = "", *, status: str = "") -> str:
    """The one form: a GET form for the access token (no method that writes).

    The hint is linked with ``aria-describedby`` rather than left as a bare
    paragraph: a description that is only *near* the input is invisible to a
    screen reader, which announces the label and the control type and stops
    there.
    """
    notice = (f'<p class="notices" role="alert">{html.escape(message)}</p>'
              if message else "")
    body = (
        notice
        + '<h2>输入访问令牌</h2>'
        + '<form method="get" action="/" class="token">'
          '<label for="t">一次性访问令牌</label>'
          '<p class="hint" id="t-hint">令牌在启动命令打印的第一行里；它每次启动都会'
          '重新生成，换进程即作废。它是本机访问口令，不是 GitHub token。</p>'
          '<input id="t" name="t" type="text" autocomplete="off" required '
          'aria-describedby="t-hint">'
          '<button type="submit">进入</button></form>'
        + (f'<p class="hint">{html.escape(status)}</p>' if status else ""))
    return page("需要访问令牌", body)


def render_not_found(paths: list[str]) -> str:
    body = ('<h2>没有这个页面</h2>'
            '<p class="empty">这个服务只回答下表列出的路径，不提供静态文件。'
            '任何其他路径一律 404，以免变成任意文件读取。</p>'
             "<ul>" + "".join(f"<li><code>{html.escape(p)}</code></li>" for p in paths)
            + "</ul>")
    return page("404", body)


def _refusal(view: dict) -> str:
    errors = list(view.get("errors") or []) or ["没有可显示的配置"]
    body = [warnings(errors, level="未能读取")]
    body.append('<p class="hint">修正后重启本服务；也可以先用 '
                '<code>python -m super_agent.cli inspect</code> 在同一台机器上核对。</p>')
    return "".join(body)


__all__ = ["VERDICTS", "human_bytes", "kv", "page", "query_form",
           "render_backups", "render_config", "render_not_found",
           "render_overview", "render_token_form", "table", "warnings"]
