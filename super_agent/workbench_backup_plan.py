"""Which files a backup carries, and which must never be in one.

Why this module exists (#81 里程碑 2a, 重设计 cid 7046538907 §5)
---------------------------------------------------------------
Two questions are asked about the same tree from opposite directions:

* **what to include** — ``config/``, ``engine.json``, the allowlist, ``handoff/``,
  the archive *index*, and the runtime state a restore needs;
* **what to exclude** — credentials, scratch, caches, regenerable cursors, and
  liveness snapshots.

They are one subject ("the selection rule") and they must agree: a file that
:func:`exclusion` names is never walked, and a walk that skipped a file always
records *why* in the manifest. Keeping them in one module means the writer and
the verifier cannot drift about it — ``verify`` re-runs :func:`scan_secret` over
the packaged bytes, and it must ask the same question the writer asked.

Three exclusions deserve their reasons here, because dropping them would look
like an omission:

* **``*.lock`` and ``*.pid``** — a restored root carrying a live-looking
  ``engine.pid`` would make the next engine refuse to start ("another engine owns
  this state dir") with no engine running. A backup must not resurrect a claim.
* **``health.json`` / ``run_heartbeat.json``** — the same hazard in prose form:
  ``phase: running`` is a dead process's last words (see ``#81`` 追加:死者遗言).
* **``cursor.json``** — ``AGENTS.md`` §2 already says the index is a cache that
  can be rebuilt by re-running; shipping it would make a stale cursor look like
  verified history after a restore.

``auth/`` is excluded by **directory name** and ``*.env`` by **file name**, and
then every included file is scanned for credential-shaped *carriers*. Two rules
rather than one: the path rule catches the credential that is where it belongs,
the content rule catches the one pasted into a config by mistake. The scan
reports the file and the rule name only — never the value, not even its length.
"""
from __future__ import annotations

import re
from pathlib import Path

#: Top-level entries a **full** backup walks. Order is irrelevant (the walk is
#: sorted afterwards) but the list is the whole answer to "what is backed up".
FULL_TOP = ("config", "engine.json", "allowlist.json", "allowlist.local.json",
            "handoff", "data", "state")

#: The same for the limited backup taken while an engine is alive: configuration
#: only, because runtime state under a live writer is a torn copy by definition.
CONFIG_TOP = ("config", "engine.json", "allowlist.json", "allowlist.local.json")

#: Walked only to the depth of the named file: a long-lived archive is user data,
#: not backup payload, and copying it is what makes a backup take hours.
ARCHIVE_INDEX = ("archive/index.json",)

#: Directory names that are never walked, anywhere in the tree.
EXCLUDED_DIRS = {
    "auth": "credentials",
    "trash": "scratch",
    "__pycache__": "scratch",
    ".git": "scratch",
    ".pytest_cache": "scratch",
    "node_modules": "scratch",
}

#: Exact file names that are never packaged, with the reason a manifest prints.
EXCLUDED_NAMES = {
    "engine.pid": "live_claim",
    "wss_bus.pid": "live_claim",
    "health.json": "liveness",
    "run_heartbeat.json": "liveness",
    "cursor.json": "regenerable",
    ".migrating": "interrupted_migration",
}

#: Suffixes that are never packaged. ``.lock`` shares the ``live_claim`` reason:
#: a lock file in a restored root refuses the next start.
EXCLUDED_SUFFIXES = {
    ".lock": "live_claim",
    ".tmp": "scratch",
    ".bak": "scratch",
    ".pyc": "scratch",
}

#: Shapes that make a *line* a credential carrier. This is a **carrier** test,
#: not the masker in :mod:`super_agent.brief`: a brief masks prose that mentions
#: a token, while a backup has to say "this file must not be shipped". The two
#: ask different questions about the same shapes, which is why this is a regex
#: over whole assignments rather than a prefix table.
_SECRET_SHAPES = (
    ("env_assignment", re.compile(
        r"^\s*(?:export\s+)?[A-Za-z_][A-Za-z0-9_]*"
        r"(?:TOKEN|SECRET|PASSWORD|PASSWD|API_KEY|_KEY)\s*=\s*[^\s\"']{8,}\s*$",
        re.MULTILINE)),
    ("github_token", re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("inline_bearer", re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{20,}")),
)


def is_excluded(rel: str, *, trash_path: str = "") -> str:
    """The rule that excludes ``rel`` (a ``/``-joined relative path), or ``""``.

    Two different questions share this name, and the first version answered both
    with a name table:

    * **a credential directory anywhere** (``auth``, ``__pycache__``, …) is
      excluded by *segment*, because ``data/auth/x`` is the same hazard as
      ``auth/x``;
    * **the recycle bin** is one configured **directory**, so it is excluded by
      *exact relative path* (``trash_path``, ``""`` when the bin is outside the
      root). Excluding it by name excluded every ``bin/`` at every depth and
      silently dropped business data from a backup that then verified clean
      (QA P0-4).
    """
    parts = rel.replace("\\", "/").split("/")
    for part in parts[:-1]:
        rule = EXCLUDED_DIRS.get(part)
        if rule:
            return rule
    name = parts[-1]
    if len(parts) == 1:
        rule = EXCLUDED_DIRS.get(name)
        if rule:
            return rule
    if trash_path and rel.replace("\\", "/").rstrip("/") == trash_path.rstrip("/"):
        return "recycle_bin"
    if trash_path and rel.replace("\\", "/").startswith(trash_path.rstrip("/") + "/"):
        return "recycle_bin"
    if name.endswith(".env") or name.startswith(".env"):
        return "credentials"
    rule = EXCLUDED_NAMES.get(name)
    if rule:
        return rule
    for suffix, rule in EXCLUDED_SUFFIXES.items():
        if name.endswith(suffix):
            return rule
    if name.startswith(".stage-"):
        return "scratch"
    return ""


def scan_text(text: str) -> str:
    """The shape ``text`` carries, or ``""``. Never returns any part of the value.

    One hit is enough: the answer feeds a refusal, and the refusal names the
    file, not the line - printing the matched run is how a scan becomes the leak
    it was meant to prevent.
    """
    for rule, pattern in _SECRET_SHAPES:
        if pattern.search(text):
            return rule
    return ""


def scan_file(path: Path) -> str:
    """The shape ``path`` carries, or ``""``.

    Bytes that do not decode as UTF-8 are skipped rather than guessed at: a token
    file is text, and a binary asset decoded with ``errors="replace"`` would
    produce runs that match nothing while costing a full read of every image in
    ``handoff/``.
    """
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return ""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    return scan_text(text)


def walk(root, *, mode: str = "full",
         trash_path: str = "") -> tuple[list[str], list[str],
                                        list[tuple[str, str]]]:
    """``(included, directories, excluded)`` relative ``/``-joined paths.

    ``excluded`` carries ``(path, rule)`` for every skipped file and directory so
    the manifest can say why a file the operator expects is not in the package.
    A directory is recorded once, at the point the walk declines to enter it: a
    per-file entry for ``trash/`` would fill the manifest with noise.

    ``directories`` is every **empty** directory inside the packed scope (QA
    7246921728 P1-1). Without it, ``data/`` and ``handoff/`` on a fresh workbench
    vanished from the package silently — ``files/`` held only ``config/agent.json``
    and ``verify`` said ``ok``, so restoring it produced a tree that ``inspect``
    reports as "内容缺＝没装好". A file list cannot express an empty directory, so
    the manifest needs a second list rather than a convention.

    Deterministic order (sorted) because two runs over an unchanged tree must
    produce the same manifest — that is what makes `verify` after a restore a
    meaningful comparison rather than a diff of traversal order.

    ``trash_path`` is the configured recycle bin's **exact relative path** when it
    sits inside the root (#151 P3), ``""`` when it does not. It matches one
    directory, not a name at any depth: excluding by name dropped every ``bin/``
    in the tree and produced a backup that was missing files and verified clean
    (QA P0-4).
    """
    base = Path(root)
    tops = CONFIG_TOP if mode == "config_only" else FULL_TOP
    files = {rel.split("/", 1)[0] for rel in ARCHIVE_INDEX}
    included: list[str] = []
    directories: list[str] = []
    excluded: list[tuple[str, str]] = []
    # Every top-level entry is considered, not just the ones in ``tops``: a
    # credential directory that was never a candidate still has to appear in the
    # manifest, or the operator cannot tell "we excluded it" from "we never
    # looked". Entries outside ``tops`` are recorded as excluded, never walked.
    for child in sorted(base.iterdir(), key=lambda p: p.name):
        name = child.name
        if child.is_dir():
            rule = EXCLUDED_DIRS.get(name) or (
                "recycle_bin" if trash_path and name == trash_path else "")
            if rule:
                excluded.append((name + "/", rule))
                continue
            if name in tops:
                _walk_tree(base, child, included, directories, excluded,
                           trash_path=trash_path)
            else:
                excluded.append((name + "/", "outside_scope"))
        elif name in tops or name in files:
            _consider(base, child, included, excluded, trash_path=trash_path)
    included.sort()
    directories.sort()
    excluded.sort()
    return included, directories, excluded


def _walk_tree(base: Path, directory: Path, included: list[str],
               directories: list[str], excluded: list[tuple[str, str]],
               *, trash_path: str = "") -> None:
    for child in sorted(directory.iterdir(), key=lambda p: p.name):
        rel = child.relative_to(base).as_posix()
        if child.is_dir():
            rule = EXCLUDED_DIRS.get(child.name) or (
                "recycle_bin" if trash_path and rel == trash_path else "")
            if rule:
                excluded.append((rel + "/", rule))
                continue
            _walk_tree(base, child, included, directories, excluded,
                       trash_path=trash_path)
        elif child.is_file():
            _consider(base, child, included, excluded, trash_path=trash_path)
    if not any(directory.iterdir()):
        directories.append(directory.relative_to(base).as_posix())


def _consider(base: Path, path: Path, included: list[str],
              excluded: list[tuple[str, str]], *, trash_path: str = "") -> None:
    rel = path.relative_to(base).as_posix()
    rule = is_excluded(rel, trash_path=trash_path)
    if rule:
        excluded.append((rel, rule))
        return
    rule = scan_file(path)
    if rule:
        # A credential carrier found in a file that should never have held one:
        # left out of the package and named in the manifest. Refusing the whole
        # backup would punish a typo in a scratch note by withholding every
        # other file, and shipping it would violate §5's first exclusion.
        excluded.append((rel, "content:" + rule))
        return
    included.append(rel)


__all__ = ["ARCHIVE_INDEX", "CONFIG_TOP", "EXCLUDED_DIRS", "EXCLUDED_NAMES",
           "EXCLUDED_SUFFIXES", "FULL_TOP", "is_excluded", "scan_file",
           "scan_text", "walk"]
