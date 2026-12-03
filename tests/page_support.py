"""Socket and polling helpers shared by the page/launcher test files (#156).

Why a module and not per-file copies: ``free_port``, ``block`` and
``wait_until`` were about to exist in three test files at once, which is the
"same logic written twice" that ``worker.md`` §3.1.0 refuses. They are test
scaffolding, not product code, so they live here rather than in ``super_agent``.

``wait_until`` is the shape §3.0.2 asks for: it returns the moment the condition
holds, and the failure names the last observation. A fixed ``time.sleep`` would
be a bet that the thing is already done, and its cost multiplies by case count.
"""
from __future__ import annotations

import os
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


def free_port() -> int:
    """A port the kernel says is free right now.

    Bind-then-close is racy in principle; a caller that needs certainty uses
    ``block``/``bind`` and treats ``EADDRINUSE`` as the answer, which is what
    the port-conflict cases do.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def block(port: int) -> socket.socket:
    """Hold ``port`` so a bind attempt fails. The caller closes it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    return sock


def wait_until(predicate, *, timeout: float, interval: float = 0.01):
    """Return as soon as ``predicate()`` holds; raise with the last observation."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(interval)
    raise AssertionError(
        f"等待 {timeout}s 后条件仍不成立（最后观测：{predicate()!r}）")


def wait_file(path, *, timeout: float = 5.0) -> None:
    """Block until ``path`` exists. A published URL file appears within a bind."""
    wait_until(path.exists, timeout=timeout)


def get(url: str, *, timeout: float = 10.0) -> tuple[int, bytes]:
    """``(status, body)``; an HTTP error status is returned, not raised."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def get_quiet(url: str, *, timeout: float = 10.0) -> None:
    """A GET whose answer is not the point — a 404 still proves the server lives."""
    try:
        urllib.request.urlopen(url, timeout=timeout).read()
    except (urllib.error.HTTPError, OSError):
        pass


def hammer(url: str, count: int, *, timeout: float = 30.0) -> None:
    """``count`` GETs in flight at once; re-raise the first failure.

    Concurrency is the load the interference criterion needs: one request at a
    time fits in a single handler thread and would never show a loop stall.
    """
    errors: list[BaseException] = []

    def one():
        try:
            status, body = get(url, timeout=timeout)
            if status != 200 or b"<" not in body:
                errors.append(AssertionError(f"{status} {body[:80]!r}"))
        except BaseException as exc:              # noqa: BLE001  re-raised below
            errors.append(exc)

    threads = [threading.Thread(target=one) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout * 2)
    if errors:
        raise errors[0]


def tree(root) -> dict:
    """``rel -> (mtime_ns, size)`` for every entry under ``root``.

    The whole-tree comparison is how "a GET writes nothing" is checked: a
    per-file assertion would miss the file the page forgot it wrote.
    """
    out = {}
    for path in sorted(root.rglob("*")):
        stat = path.stat()
        out[path.relative_to(root).as_posix()] = (stat.st_mtime_ns, stat.st_size)
    return out


def bind_workbench_env():
    """Point the product at a scratch workbench, and hand back the undo.

    Four files used to spell this out line for line (#189 QA P1-2): a case builds
    a temporary tree, sets ``WORKBENCH_ENV``/``ENV_FILE`` to it, and must clear
    the module cache before and after — ``agent_config`` caches its answer, so a
    stale cache reads the previous tree and the case fails for a reason that has
    nothing to do with the code under test. One copy means the next file cannot
    forget the reset.

    **Call it before building the tree is read**; ``restore()`` goes in
    ``addCleanup`` so a failing case does not leave the environment pointing at a
    directory that is about to be deleted.

    Returns the restore callable. Usage::

        restore = bind_workbench_env()
        self.addCleanup(restore)
    """
    from super_agent import agent_config, workbench_root

    keys = (workbench_root.WORKBENCH_ENV, agent_config.ENV_FILE)
    saved = {key: os.environ.get(key) for key in keys}
    for key in keys:
        os.environ.pop(key, None)
    agent_config._reset_cache()

    def restore() -> None:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        agent_config._reset_cache()

    return restore


def third_party_imports(path, tempting) -> list[str]:
    """Import lines in ``path`` whose root package is in ``tempting``.

    One implementation because the rule was written **twice** before: #149 and
    #81 each kept their own copy with their own module list, and the lists had
    already drifted (3 modules vs 7). Two copies of one assertion is two places
    for it to become half-true.
    """
    hits = []
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped.startswith(("import ", "from ")):
            continue
        target = stripped.split()[1]
        if target.split(".")[0] in tempting:
            hits.append(stripped)
    return hits


def page_modules(root) -> list:
    """Every ``workbench_ui*.py`` under ``root/super_agent``, sorted.

    A glob rather than a curated list: a new page module is covered the moment
    it exists, and there is no list to forget to update.
    """
    return sorted((root / "super_agent").glob("workbench_ui*.py"))


#: Third-party names a page like this is tempted to reach for. Shared so the
#: dependency rule is one list: #149 and #81 each kept their own copy and they
#: had already drifted (3 modules vs 7) while claiming to be the same rule.
TEMPTING = frozenset({"aiohttp", "requests", "flask", "fastapi", "jinja2",
                      "django", "starlette", "tornado", "bottle"})


def assert_page_invariants(case, pages, *, allow_urls=(), require_meta=False,
                           check_http=False, check_lang=True):
    """The markup rules every page of the workbench service is held to.

    Four files asserted these separately (#184): one ``<h1>``, a caption per
    table, no script, no external asset. The page dictionaries differ per file,
    the rules do not -- adding a fifth rule used to mean editing four places.

    ``allow_urls`` are the URLs a page may legitimately print (a GitHub
    permalink). ``require_meta`` adds the charset check, ``check_http`` the
    plain-``http://`` sweep and ``check_lang`` the ``<html lang>`` check. The
    first two are off by default and ``check_lang`` is on, because that is
    exactly what each of the four files asserted: a merge must not add a rule
    to a file that never had it (#184 QA cid 7336266887 P2-3).
    """
    for name, page in pages.items():
        if check_lang:
            case.assertIn('<html lang="zh-CN">', page, name)
        if require_meta:
            head = page.split("</head>", 1)[0]
            case.assertIn('<meta charset="utf-8">', head, name)
        case.assertEqual(page.count("<h1>"), 1, name)
        case.assertEqual(page.count("<table>"), page.count("<caption>"),
                         f"{name}：每个 table 都要有 caption")
        case.assertNotIn("<script", page, name)
        residue = page
        for url in allow_urls:
            residue = residue.replace(url, "")
        case.assertNotIn("https://", residue, name)
        if check_http:
            residue = residue.replace("http://127.0.0.1", "")
            case.assertNotIn("http://", residue, name)


def assert_m3_guards(case, server, paths, *, token, get, secret="",
                     post_path=None, json_path=None):
    """Criterion M3: one token, one host guard, one read-only verb.

    Three files asserted the same middleware over different URL lists (#184).
    The middleware is ``workbench_ui_serve``'s; only the paths differ, so the
    paths are the argument and the assertion lives here.

    ``get(server, path, token=None, host=None) -> (status, body)`` keeps each
    file's own request helper -- their signatures differ and reconciling them
    would be a second change hidden inside this one.
    """
    for path in paths:
        status, body = get(server, path)
        case.assertEqual(status, 401, path)
        if secret:
            case.assertNotIn(secret, body, path)
    status, _body = get(server, paths[0], token=token, host="evil.example:80")
    case.assertEqual(status, 421)
    if json_path:
        status, body = get(server, json_path)
        case.assertEqual(status, 401, json_path)
        case.assertNotIn("<html", body, json_path)
        if secret:
            # The original loop checked the body of the JSON path too: a 401
            # that echoes the repository name hands a caller the very fact the
            # token was there to withhold (QA cid 7336266887).
            case.assertNotIn(secret, body, json_path)
    if post_path:
        url = f"http://127.0.0.1:{server.server_address[1]}{post_path}"
        url += ("&" if "?" in url else "?") + f"t={token}"
        request = urllib.request.Request(url, data=b"{}", method="POST")
        try:
            urllib.request.urlopen(request, timeout=10)
            case.fail("POST 不该成功")
        except urllib.error.HTTPError as exc:
            case.assertEqual(exc.code, 405)


def token_url(port: int, path: str, token: str = "t") -> str:
    """``http://127.0.0.1:<port><path>?t=<token>``, with ``&`` when a query exists."""
    return (f"http://127.0.0.1:{port}{path}"
            + ("&" if "?" in path else "?") + f"t={token}")


def get_text(port: int, path: str, token: str = "t",
             *, timeout: float = 10.0) -> tuple[int, str]:
    """``(status, body)`` as **text**; an HTTP error status is returned, not raised.

    Same shape as :func:`get`, which returns bytes: a case that asserts on markup
    wants the decoded string, and decoding it at four call sites is where one of
    them forgets ``utf-8``.
    """
    try:
        with urllib.request.urlopen(token_url(port, path, token),
                                    timeout=timeout) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def post_form(port: int, path: str, fields: dict, token: str = "t",
              *, timeout: float = 10.0) -> tuple[int, str]:
    """POST one urlencoded form; ``(status, text)``, an error status returned."""
    body = urllib.parse.urlencode(fields).encode("utf-8")
    request = urllib.request.Request(token_url(port, path, token), data=body,
                                     method="POST")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def form_value(page: str, name: str) -> str:
    """The ``value`` a hidden input named ``name`` carries, or ``KeyError``.

    Used by the answer-form cases: the value is not a constant (it is derived per
    request), so the only way to submit the form is to read it out of the page.
    """
    marker = f'name="{name}" value="'
    start = page.index(marker) + len(marker)
    return page[start:page.index('"', start)]


__all__ = ["TEMPTING", "assert_m3_guards", "assert_page_invariants",
           "bind_workbench_env", "block",
           "form_value", "free_port", "get", "get_quiet", "get_text", "hammer",
           "page_modules", "post_form", "third_party_imports", "token_url",
           "tree", "wait_file", "wait_until"]
