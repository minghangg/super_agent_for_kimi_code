"""The GitHub transport: one request, its headers, its token, its cache.

Why this module exists (#166)
-----------------------------
``issue_cli`` was over the size target and owed a 5 % cleanup on its next touch.
What it held was two subjects: the *policy* (who may do what, what a title looks
like, which issue is bindable) and the *transport* (build headers, send, decode,
remember which labels exist). Only the second one can move without changing what
the CLI promises, and it moves here.

Nothing in this module decides whether a call is allowed. ``_check`` and the
policy table stay in ``issue_cli``: a module that both authorises and performs a
write is the shape that produced the duplicated permission table this file
exists to avoid.

Token handling keeps its two rules from the CLI's docstring, unchanged:

* the variable name and the default file both come from ``agent_config``
  (``github.token_env`` / ``github.token_file``), so a deployment names its own
  credential source;
* **no value is ever printed**, not even inside an error message.

The label cache is here rather than in the CLI because it is keyed by repository
and consulted by the transport: ``_label_exists`` is a "did this 404" question,
not a policy question, and a second cache elsewhere would answer it from a
different snapshot.
"""
from __future__ import annotations

import urllib.parse
from pathlib import Path

from . import agent_config
from . import role_config as roles_mod
from .github.pagination import PageFetchFailed, walk_pages
from .github.errors import SourceError

API = "https://api.github.com"

#: Comments per page. The API maximum, and the number the walk reads as "this
#: page was short, so the history ended".
COMMENTS_PER_PAGE = 100

#: Label names that drive behaviour, as opposed to ones that only record state.
HOLD_LABEL = "stage:on-hold"

#: Repositories whose label set has been read in this process. A label that
#: exists does not stop existing, and the cost of being wrong (one extra POST
#: answered 422) is cheaper than a request per checked name.
LABEL_CACHE: dict[str, set] = {}


class TokenMissing(RuntimeError):
    """No token could be read. Carries the source names, never a value.

    Not a ``config.ConfigError``: a missing credential is a deployment problem
    the caller reports with its own exit code, and the CLI already has one code
    for refusals. Keeping it a sibling means the CLI decides the code, not this
    module.
    """


def token(env_file: str | None = None, *, project: str | None = None) -> str:
    """The token value, for ``project`` when it names one.

    Order (#182): the project's own file, then the variable ``agent_config``
    names, then an explicit ``--env-file``, then the declared
    ``github.token_file``. The project level is new and comes first because it is
    the more specific answer; the rest is the order this CLI has always had, so a
    deployment without a project credential reads exactly what it read before.
    Nothing here prints a value -- only the source name.
    """
    from .github import credential as credential_mod

    env_name, _default_file = agent_config.token_source()
    try:
        value, _origin = credential_mod.resolve(
            project, env_file=env_file, env_name=env_name, env_first=True)
    except credential_mod.CredentialMissing as exc:
        raise TokenMissing(str(exc)) from None
    return value


def headers(env_file: str | None, table: roles_mod.RoleConfig, *,
            project: str | None = None) -> dict:
    return {
        "Authorization": f"Bearer {token(env_file, project=project)}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": table.user_agent,
    }


def call(method: str, path: str, payload: dict | None = None, *,
         dry_run: bool = False, env_file: str | None = None,
         project: str | None = None,
         table: roles_mod.RoleConfig | None = None,
         default_roles: Path | None = None) -> dict:
    """One API call. ``--dry-run`` prints it and sends nothing.

    The printed preview carries the body's **first and last line**, not just the
    payload's key names: the first line is the role prefix and the last one is
    the session marker, and those two are exactly what a caller has to see
    before sending a verdict.
    """
    url = f"{API}{path}"
    if dry_run:
        print(f"[dry-run] {method} {url}  body_keys={list(payload or {})}")
        body = str((payload or {}).get("body") or "")
        lines = [line for line in body.splitlines() if line.strip()]
        if lines:
            print(f"  body[0]: {lines[0]}")
            if len(lines) > 1:
                print(f"  body[-1]: {lines[-1]}")
        return {"dry_run": True}
    head = headers(env_file, table or _fallback_roles(default_roles),
                   project=project)
    if payload is not None:
        head["Content-Type"] = "application/json"
    from .github import write_client
    return write_client.request_or_exit(
        url, method=method, path=path, headers=head, payload=payload)


class PageRead:
    """One page: the parsed body plus the headers ``Link`` rides in.

    Not a tuple: ``body`` is what most callers want and ``headers`` is the one
    extra fact a listing walk needs, so naming both keeps a caller from
    unpacking in the wrong order.
    """

    __slots__ = ("body", "headers")

    def __init__(self, body, headers: dict | None = None):
        self.body = body
        self.headers = dict(headers or {})


def call_page(method: str, path: str, payload: dict | None = None, *,
              dry_run: bool = False, env_file: str | None = None,
              project: str | None = None,
              table: roles_mod.RoleConfig | None = None,
              default_roles: Path | None = None) -> PageRead:
    """Like :func:`call`, but keeps the response headers (P4-4).

    A listing walk cannot paginate without ``Link``, and :func:`call` returns
    the body alone. This is the same request -- same headers, same token
    source, same ``SystemExit`` text -- with the headers kept. GET only:
    pagination is a read, and a write that needed headers would be a different
    question.
    """
    if str(method).upper() != "GET":
        raise ValueError(f"call_page is GET-only, got {method}")
    url = f"{API}{path}"
    if dry_run:
        print(f"[dry-run] {method} {url}  body_keys=[]")
        return PageRead({}, {})
    from .github import client
    head = headers(env_file, table or _fallback_roles(default_roles),
                   project=project)
    try:
        resp = client.get(url, headers=head, timeout_s=30.0)
    except client.HttpError as exc:
        # Same two shapes ``request_or_exit`` raises, so an ``except
        # SystemExit`` caller keeps seeing one kind of failure.
        if exc.status:
            raise SystemExit(f"GitHub API {exc.status} {method} {path}"
                             f"：{exc.detail}") from exc
        raise SystemExit(f"GitHub API 请求未完成（{method} {path}）"
                         f"：{exc.kind}: {exc.detail}") from exc
    return PageRead(resp.body, resp.headers)


def call_raw(method: str, path: str, payload: dict | None = None, *,
             dry_run: bool = False, env_file: str | None = None,
             project: str | None = None,
             table: roles_mod.RoleConfig | None = None,
             default_roles: Path | None = None) -> dict:
    """Like :func:`call`, but an HTTP error is returned instead of raised."""
    url = f"{API}{path}" if not str(path).startswith("http") else str(path)
    if dry_run:
        print(f"[dry-run] {method} {url}  body_keys={list(payload or {})}")
        return {"dry_run": True}
    head = headers(env_file, table or _fallback_roles(default_roles),
                   project=project)
    if payload is not None:
        head["Content-Type"] = "application/json"
    from .github import write_client
    result = write_client.request(url, method=method, headers=head, payload=payload)
    out = result["body"] if isinstance(result["body"], dict) else {}
    out.setdefault("_status", result["_status"])
    if result["error"]:
        out.setdefault("_error", result["error"])
    return out


def file_get(url: str, *, env_file: str | None = None, project: str | None = None,
             table: roles_mod.RoleConfig | None = None,
             default_roles: Path | None = None) -> dict:
    full = url if str(url).startswith("http") else f"{API}{url}"
    from .github import write_client
    return write_client.request_or_exit(
        full, method="GET", path=url,
        headers=headers(env_file, table or _fallback_roles(default_roles),
                        project=project))


def _fallback_roles(default_roles: Path | None) -> roles_mod.RoleConfig:
    """The role table when a caller passed none.

    The CLI always passes one, so this is for the paths that did not: the
    ``--dry-run`` refusal and the two probes. ``default_roles`` is threaded in
    rather than imported so this module does not gain a second opinion about
    where the untracked role file lives.
    """
    if default_roles is None:
        raise RuntimeError("issue_transport: 未给角色表，也没有默认路径可退回")
    return roles_mod.load(default_roles)


def rows(value) -> list:
    return value if isinstance(value, list) else []


def label_exists(repo: str, name: str, **kw) -> bool:
    cached = LABEL_CACHE.get(repo)
    if cached is not None and name in cached:
        return True
    out = call_raw("GET", f"/repos/{repo}/labels/{urllib.parse.quote(name, safe='')}", **kw)
    if out.get("_status") == 200 and out.get("name"):
        LABEL_CACHE.setdefault(repo, set()).add(name)
        return True
    return False


def list_repo_labels(repo: str, **kw) -> list[dict]:
    out: list[dict] = []
    for page in range(1, 11):
        data = file_get(f"/repos/{repo}/labels?per_page=100&page={page}", **kw)
        if not isinstance(data, list) or not data:
            break
        out.extend(x for x in data if isinstance(x, dict))
        if len(data) < 100:
            break
    for item in out:
        LABEL_CACHE.setdefault(repo, set()).add(str(item.get("name")))
    return out


def live_issue_numbers(repo: str, **kw) -> list[int]:
    """Open issues that are **not** held. Printing only; never blocks a command.

    The engine skips a held issue entirely, so a listing that included them
    would promise an issue is being worked when nothing reads it.
    """
    try:
        got = call("GET", f"/repos/{repo}/issues?state=open&per_page=100", **kw)
    except Exception:      # noqa: BLE001  printing only; never blocks the command
        return []
    out = []
    for row in rows(got):
        if not isinstance(row, dict) or not row.get("number") or row.get("pull_request"):
            continue
        names = {str((x or {}).get("name") or "") for x in (row.get("labels") or [])}
        if HOLD_LABEL not in names:
            out.append(int(row["number"]))
    return sorted(out)


def has_qa_comment(repo: str, issue: int, **kw) -> bool:
    """True when a QA conclusion exists, in either of the two legal shapes.

    Two shapes are legal and both appear in history:

    1. **Five-part header** (``session_contract.md`` §6, the current rule):
       ``[qa-<key>]-[完工|退回]-[notify]-[project]-[cid] [QA] 结论：…``.
       Here ``[QA]`` sits on the header line but is not the first token.
    2. **Bare marker** (the older rule): the body starts with ``[QA]``.

    Checking only shape 2 made every QA conclusion written under the current
    contract invisible to ``close``, so a correctly reviewed issue could not be
    closed (#129, 2026-11-25). The fix accepts the marker anywhere on the first
    non-empty line; it still does not accept a mention buried in prose, because
    only the first line is examined.

    The comments endpoint is oldest-first and paginated, so reading page 1 alone
    answered "no QA" for every conclusion past the 100th comment. The walk
    follows ``Link`` to the end of the history before saying False.

    A failure is never folded into ``False``: a page that cannot be read means
    the history was not proven empty, and returning False there would turn a
    network fault into a policy refusal on the ``close`` path. The failure keeps
    the transport's one shape, ``SystemExit``, so the CLI's error surface does
    not gain a second kind of crash.
    """
    path = f"/repos/{repo}/issues/{issue}/comments"

    def page_of(n: int, url: str | None = None):
        # ``call_page`` raises ``SystemExit`` on an HTTP error, which is a
        # ``BaseException`` and so would slip past the walk's wrapper. Turning
        # it into ``SourceError`` here is what gives the walk the page number
        # and keeps the original text (same seam as ``issue_cli_query``).
        target = url or f"{path}?per_page={COMMENTS_PER_PAGE}&page={n}"
        try:
            read = call_page("GET", target, **kw)
        except SystemExit as exc:
            raise SourceError(str(exc)) from exc
        got = rows(read.body if read is not None else None)
        return len(got), got, dict(getattr(read, "headers", {}) or {})

    try:
        walked = walk_pages(page_of, page_size=COMMENTS_PER_PAGE)
    except PageFetchFailed as exc:
        raise SystemExit(f"评论列表没有读完（{exc}）：不能判定 #{issue} 有没有 "
                         f"[QA] 结论") from exc
    for row in walked.rows:
        first = ""
        for line in str(row.get("body", "")).splitlines():
            if line.strip():
                first = line.lstrip()
                break
        if not first:
            continue
        if "[QA]" in first:
            return True
    if not walked.complete:
        raise SystemExit(f"评论列表没有读完（{walked.reason}）：不能判定 #{issue} "
                         f"有没有 [QA] 结论")
    return False
