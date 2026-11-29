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

import socket
import threading
import time
import urllib.error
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


__all__ = ["block", "free_port", "get", "get_quiet", "hammer", "page_modules",
           "third_party_imports", "tree", "wait_file", "wait_until"]
