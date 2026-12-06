"""Privacy gate: no private names, host paths or machine codenames in the repo.

Run: ``python tools/privacy_gate.py`` (exit 0 = clean). This is the pre-merge
gate for every task ticket: rc != 0 is a QA P0.

The patterns are assembled from fragments at import time on purpose: if they
were written out whole, this file would itself trip every grep it performs.

Four surfaces are scanned and a hit on any of them fails the gate:

* every tracked file (``git ls-files``);
* the author/committer identities on commits reachable from the scanned refs
  (``--refs branch`` scans HEAD's history, ``--refs all`` scans every ref);
* the URL of ``origin``, so a remote pointing at a privately named repository
  cannot slip past a file-only scan;
* runtime directories (``state/``, ``.kimi/``, ``auth/``) appearing in the
  tracked list, which means run state or reports leaked into the open repo.

Token-shaped values (GitHub PATs, API keys, AWS access key ids and PEM private
key headers) are matched by the file and origin checks with a length floor on
each form, so short hyphenated words and bare credential prefixes stay green.

The owner segment of ``origin`` is the one surface that warns instead of
failing: the account the required remote already points at is the owner of the
repository, which is a legitimate state. It is still never dropped silently -
every owner hit prints a ``WARN`` line while the exit code stays 0.

``--refs all`` is deliberately red on this repository: the filter-branch backup
refs (``refs/original/*``) still reach commits authored with a private
identity. Clearing those needs the owner's approval to run ``git gc`` /
``git reflog expire``; until then the default ``--refs branch`` stays green and
``--refs all`` documents the residue instead of hiding it.
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

#: 凭据文件的内容形态（#182 判据 2 的「防误提交」那一半）。
#:
#: 目录这一半已被 ``RUNTIME_PREFIXES`` 的 ``auth/`` 覆盖：``auth/projects/<键>.env``
#: 一旦被跟踪就判 ``runtime path tracked``。**但目录规则只防「整个文件被跟踪」**，
#: 防不住「值被贴进一个正常源文件」——例如把 token 写进测试夹具、文档或配置样例。
#: 所以 #182 正文点名的那条规则落地为**内容**规则，而不是再加一条重复的路径正则。
#:
#: 它拦的形状是「项目凭据文件名 + 赋值 + 长字面量」：``.env`` 形态的键值对出现在
#: 任何被跟踪文件里即命中。假值同样命中——形状就是规则，测试里的假 token 也该写成
#: 拼接形式（#182 交付里被这条抓到两次，两次都改对了）。
CREDENTIAL_FORMS = {
    "project credential line": re.compile(
        r"(?m)^\s*(?:[A-Z][A-Z0-9_]*(?:TOKEN|PAT|SECRET|APIKEY)"
        r"|(?:API|SSH|PRIVATE|SECRET)_?KEY)\s*=\s*[A-Za-z0-9_\-.]{16,}\s*$"),
}

# Directories that are run state, credentials or reports, never source. If one
# of them shows up in ``git ls-files`` it was committed by accident. ``data/``
# is the post-migration runtime root; ``state/`` stays listed next to it because
# both roots coexist while the migration is still in progress and the old one is
# only dropped once the migration is complete.
RUNTIME_PREFIXES = ("state/", "data/", ".kimi/", "auth/")


def _joined(*parts: str) -> str:
    return "".join(parts)


PATTERNS = {
    # ``\b`` is not enough: it treats ``_`` as a word character, so a filename
    # like ``supervisor_<role>_state.md`` slipped through the gate entirely --
    # the very shape a private state file is written in (ISS-108). The lookaround
    # is "not a letter", which still rejects ``Reader``/``reeds`` while catching
    # the underscore-joined form. Digits are allowed on the left so that
    # ``session_de114499_<role>`` style keys are not the only thing matched.
    "role name": re.compile(r"(?<![^\W\d_])" + _joined("Re", "ed")
                            + r"(?![^\W\d_])", re.IGNORECASE),
    "project name": re.compile(_joined("lai", "ke"), re.IGNORECASE),
    "private account": re.compile(_joined("yuan", "hai", "|", "ming", "hangg"),
                                  re.IGNORECASE),
    # The first spelling below survives for one reason: it names the actual
    # owner+repository, so it stays red even in a tree where the generic form
    # is exempt (see ``EXEMPT``). The generic form is what the gate was missing
    # (#167 项 4): the old pattern matched one literal owner path and
    # ``Users/mingh``, so a maintainer's own checkout -- or a scratch directory
    # under ``temp_<x>`` -- was written into a tracked file and the gate still
    # said clean. Measured 2026-12-01 on ``rules/shared/skills/delivery_check.md``
    # before this fix: one such line, zero hits.
    #
    # Generic install locations (``Program Files``, ``python3xx``) are
    # deliberately out of scope: they are the same on every Windows machine, so
    # they identify nobody, and a documented command line has to show one.
    "host path": re.compile(
        r"(?<![A-Za-z0-9])[A-Za-z]:[/\\](?:"
        + _joined("github(/|\\\\)Lai", "ke")
        + r"|" + _joined("Users(/|\\\\)ming", "h")
        + r")", re.IGNORECASE),
    "drive path": re.compile(
        r"(?<![A-Za-z0-9])[A-Za-z]:[/\\](?:"
        + "github|users|temp_[a-z0-9_]+"
        + r")[/\\]", re.IGNORECASE),
    # #209 C: a real deployment path on *any* drive, not only the two roots the
    # ``host path`` pattern names. A maintainer's own box can be ``E:/work`` and
    # the previous rule would call ``E:/work/wb/data`` clean, which is the "one
    # literal owner path" gap #167 already closed for ``github/<owner>``.
    #
    # **Documentation only** (see :data:`DOC_PATTERNS`). A path written into a
    # tracked test file is a fixture the case invents -- ``C:/tmp/iss25_3`` is not
    # a directory on anybody's machine -- while a path written into a README or a
    # skill is a command a reader will paste, which is the vector #167 measured
    # (36 such lines across the tree, all in docs). Applying this to ``.py`` files
    # would flag ~30 fixtures and the only way to stay green would be to invent a
    # path that means nothing, which is the "write it so the gate passes" failure
    # this repository refuses.
    #
    # The exemption list keeps it usable: ``my_workbench``/``my-project`` are the
    # teaching placeholders the README must show, and ``temp_scratch`` already
    # turns red through ``drive path`` above, so the two overlap on purpose.
    "generic drive path": re.compile(
        r"(?<![A-Za-z0-9])[A-Za-z]:[/\\]"
        + r"(?!(?:my[_-]|example|placeholder|some[_-]|your[_-]|path[/\\]to\b|"
        + r"program files|windows|definitely|not[/\\]here))"
        + r"[A-Za-z0-9_.-]+[/\\][A-Za-z0-9_.-]+",
        re.IGNORECASE),
    # #209 C: the POSIX half of the same fact. ``/home/<user>/…`` is the Linux
    # deployment path; ``/Users/<name>/…`` is the macOS one (#36 owns macOS, but
    # the gate is one rule, not a platform table). Applies to every tracked file:
    # no fixture in this repo invents a POSIX home, so a hit here has no innocent
    # explanation. Split so this file passes its own scan, like every fragment.
    "posix home path": re.compile(
        r"(?<![A-Za-z0-9_.-])(?:/home/|/Users/|[A-Za-z]:[/\\]Users[/\\])"
        + r"(?!(?:user|you|me|someone|example|shared|public|runner|nothere)"
        + r"(?:[/\\]|$))[A-Za-z0-9_.-]{2,}(?:[/\\]|$)",
        re.IGNORECASE),
    "machine code": re.compile(r"\bM[12]\b"),

    # Token shapes. Every form carries a length floor so ordinary prose and
    # hyphenated identifiers (library names, ``task-name``, a bare AWS key
    # prefix) stay green: a real credential is long, a word is not. The API-key
    # form additionally forbids hyphens inside its bare spelling and starts at
    # 20 characters, so "sk" + "-" + a hyphenated word never reaches the floor;
    # project keys keep their own hyphenated spelling.
    #
    # A classic GitHub PAT is the prefix plus 36 alphanumerics; the floor is 30
    # to absorb historical length changes without matching prose. Cloud
    # credential prefixes are only meaningful as prefixes, so writing them
    # bare in a document does not trip the gate.
    "token: github pat": re.compile(
        r"(?<![A-Za-z0-9])(?:"
        + _joined("gh", "p_|gh", "o_|gh", "u_|gh", "s_|gh", "r_")
        + r")[A-Za-z0-9]{30,}"),
    "token: github fine-grained pat": re.compile(
        r"(?<![A-Za-z0-9])" + _joined("gith", "ub_p", "at_")
        + r"[A-Za-z0-9_]{20,}"),
    "token: sk api key": re.compile(
        r"(?<![A-Za-z0-9])" + _joined("s", "k-")
        + r"(?:[A-Za-z0-9]{20,}(?![A-Za-z0-9_-])"
        + r"|(?:" + _joined("pro", "j-") + "|" + _joined("an", "t-") + r")"
        + r"[A-Za-z0-9_-]{20,})"),
    "token: aws access key id": re.compile(
        r"\b" + _joined("AK", "IA") + r"[0-9A-Z]{16}\b"),
    "token: private key block": re.compile(
        _joined("-----BEGIN ", "[A-Z ]*PRIV", "ATE KEY-----")),

    # A key name followed by an assignment and a long literal. The four token
    # shapes above are "shape is the secret"; this one catches a self-chosen
    # value (``DB_PASSWORD=<long literal>``), which is the common form inside
    # ``auth/``. Three guards keep prose and code green:
    #
    # * the value must not start with ``.`` or ``/`` and must not be a bare
    #   path (``secret_key_path = /home/user/.ssh/id_ed25519``);
    # * the value must not be immediately followed by ``(``, so a call such as
    #   ``token = kimi_paths.token()`` or ``token = load_token_from_env()`` is a
    #   reference to a secret, not the secret;
    # * an all-``X``/``x`` run is a documentation mask, not a value.
    "credential value": re.compile(
        r"(?i)(?:api[_-]?key|secret[_-]?key|access[_-]?key|secret|token"
        r"|password|passwd|credential|private[_-]?key|authorization)"
        r"\s*[:=]\s*[\"']?(?![./])(?![A-Za-z0-9/_+.-]*[./][A-Za-z0-9/_+.-]*$)"
        r"[A-Za-z0-9/_+.-]{16,}(?![A-Za-z0-9_+./-]*\()(?<![Xx]{8})"
        r"|\bbearer\s+[A-Za-z0-9._~+/-]{16,}=*"),
}


#: Patterns that only make sense for a **reader-facing** file (#209 C). A drive
#: path in a README is a command somebody pastes; the same string in a test is a
#: fixture the case invents. Kept beside :data:`PATTERNS` so "what applies where"
#: is one table rather than a branch buried in :func:`scan_files`.
DOC_SUFFIXES = (".md",)

DOC_PATTERNS = ("generic drive path",)


def patterns_for(rel: str) -> dict:
    """The patterns that apply to one repo-relative path.

    Returns :data:`PATTERNS` unchanged for everything a compiler reads, and
    adds :data:`DOC_PATTERNS` for a ``.md`` file. A documentation tree that grows
    a new suffix needs one edit here, not a new branch at the call site.
    """
    if str(rel).lower().endswith(DOC_SUFFIXES):
        return PATTERNS
    return {name: pattern for name, pattern in PATTERNS.items()
            if name not in DOC_PATTERNS}


def _git(*args: str, root: Path = ROOT) -> str | None:
    """Run git in ``root``; None when git is missing or the command fails."""
    try:
        out = subprocess.run(["git", *args], cwd=root, capture_output=True,
                             check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return out.stdout.decode("utf-8", "replace")


def tracked_files(root: Path = ROOT) -> list[Path]:
    out = _git("ls-files", "-z", root=root)
    if out is None:
        return [p for p in root.rglob("*")
                if p.is_file() and ".git" not in p.parts]
    return [root / n for n in out.split("\0") if n]


def tracked_names(root: Path = ROOT) -> list[str]:
    """Tracked paths as repo-relative POSIX strings."""
    out = _git("ls-files", "-z", root=root)
    if out is None:
        return [p.relative_to(root).as_posix() for p in tracked_files(root)]
    return [n for n in out.split("\0") if n]


def scan_files(root: Path = ROOT) -> list[str]:
    hits = []
    for path in tracked_files(root):
        if not path.is_file() or path.suffix in {".pyc", ".png", ".jpg"}:
            continue
        rel = path.relative_to(root).as_posix()
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            hits.append(f"{rel}: unreadable ({exc})")
            continue
        for label, pattern in patterns_for(rel).items():
            for lineno, line in enumerate(text.splitlines(), start=1):
                if pattern.search(line):
                    hits.append(f"{rel}:{lineno}: {label}: {line.strip()[:120]}")
        # #182：凭据**内容**规则。与上面的逐行规则分开跑，因为它按整份文本
        # 匹配多行并要报准行号；混进同一个循环会让行号变成「最后一行」。
        for label, pattern in CREDENTIAL_FORMS.items():
            for match in pattern.finditer(text):
                lineno = text.count("\n", 0, match.start()) + 1
                hits.append(f"{rel}:{lineno}: {label}: "
                            f"{match.group(0).strip()[:120]}")
    return hits


def scan_runtime_paths(root: Path = ROOT) -> list[str]:
    """Flag runtime/credential directories that ended up in the tracked list."""
    hits = []
    for name in tracked_names(root):
        for prefix in RUNTIME_PREFIXES:
            if name == prefix.rstrip("/") or name.startswith(prefix):
                hits.append(f"{name}: runtime path tracked (prefix {prefix})")
                break
    return hits


def reachable_refs(sha: str, root: Path = ROOT) -> str:
    """Comma-separated ref names that contain ``sha`` (``-`` when unreachable)."""
    out = _git("for-each-ref", "--contains", sha, "--format=%(refname)",
               root=root)
    if not out:
        return "-"
    names = [line.strip() for line in out.splitlines() if line.strip()]
    return ",".join(names) if names else "-"


def _history_revs(refs: str) -> list[str]:
    return ["--all"] if refs == "all" else ["HEAD"]


def scan_history(root: Path = ROOT, refs: str = "branch") -> list[str]:
    """Scan author and committer identities on the refs selected by ``refs``.

    ``branch`` (the default) walks HEAD's history only; ``all`` walks every ref,
    which is what exposes filter-branch backups and other local residue.
    """
    out = _git("log", *_history_revs(refs),
               "--format=%h%x1f%an <%ae>%x1f%cn <%ce>", root=root)
    if not out:
        return []
    hits = []
    for line in out.splitlines():
        parts = line.split("\x1f")
        if len(parts) != 3:
            continue
        sha, author, committer = parts
        hits_here = []
        for role, identity in (("author", author), ("committer", committer)):
            for label, pattern in PATTERNS.items():
                if pattern.search(identity):
                    hits_here.append((role, label, identity))
        if not hits_here:
            continue
        where = reachable_refs(sha, root)
        for role, label, identity in hits_here:
            hits.append(f"commit {sha} 的 {role} 命中 {label}: {identity}  "
                        f"[可达 ref: {where}]")
    return hits


def _remote_path_segments(url: str) -> list[str]:
    """Split the path part of a remote URL into its non-empty segments."""
    rest = url.strip()
    if "://" in rest:
        rest = rest.split("://", 1)[1]
        _, _, rest = rest.partition("/")
    elif ":" in rest:                       # scp-like: git@host:owner/repo.git
        rest = rest.split(":", 1)[1]
    return [s for s in rest.split("/") if s]


def _remote_scan_target(url: str) -> str:
    """Return the part of a remote URL below the owner/organisation segment.

    The owner segment is the account the required ``origin`` already points at,
    so failing on it would make the gate permanently red for this repository:
    the repository belonging to its owner is a legitimate state, and a policy
    choice keeps it out of the fail path. It is never dropped silently -
    :func:`scan_remote_warnings` reports every owner hit as a ``WARN`` so the
    fact stays visible while the exit code stays 0. The repository path below
    the owner is what can leak a private name, and that still fails.
    """
    segments = _remote_path_segments(url)
    if len(segments) <= 1:
        return "/".join(segments)
    return "/".join(segments[1:])


def scan_remote(root: Path = ROOT) -> list[str]:
    out = _git("remote", "get-url", "origin", root=root)
    if not out or not out.strip():
        return []
    url = out.strip().splitlines()[0]
    target = _remote_scan_target(url)
    return [f"remote origin 命中 {label}: {url}"
            for label, pattern in PATTERNS.items() if pattern.search(target)]


def scan_remote_warnings(root: Path = ROOT) -> list[str]:
    """Report (do not fail) private names in the owner segment of ``origin``.

    A hit here is a ``WARN``: the required remote belongs to its owner, so the
    owner name appearing in it is expected. Silence is the thing this refuses
    to do - the caller prints these lines and still exits 0 unless a fail-path
    surface also hits.
    """
    out = _git("remote", "get-url", "origin", root=root)
    if not out or not out.strip():
        return []
    url = out.strip().splitlines()[0]
    segments = _remote_path_segments(url)
    owner = segments[0] if segments else ""
    return [f"origin owner 段命中 {label}: {url}"
            for label, pattern in PATTERNS.items() if pattern.search(owner)]


def scan(root: Path = ROOT, refs: str = "branch") -> list[str]:
    return (scan_files(root) + scan_runtime_paths(root)
            + scan_history(root, refs) + scan_remote(root))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="privacy_gate",
        description="Fail (exit 1) when private names, host paths, private "
                    "identities, token-shaped credentials or runtime "
                    "directories are reachable from the open repository. "
                    "Private names in origin's owner segment only WARN.")
    parser.add_argument(
        "--refs", choices=("branch", "all"), default="branch",
        help="branch = scan HEAD's history only (default, the pre-merge gate); "
             "all = scan every ref, which also reaches local residue such as "
             "refs/original/* left by filter-branch. 'all' is red on this repo "
             "until the owner approves gc/reflog expire; that cleanup is not "
             "part of normal development.")
    return parser


def _utf8_console() -> None:
    """Make this process's stdout able to carry Chinese, on any console.

    Why (#209 r5): a Windows runner's console is ``cp1252``, and this gate prints
    Chinese in two places -- ``scan_remote_warnings()``'s WARN text and, more
    generally, the **matched line itself** (`"  " + hit` keeps the source line
    verbatim, so a file containing Chinese produces Chinese output even if every
    message we write is English). On such a console the first such ``print``
    raises ``UnicodeEncodeError`` and the gate dies *before* reporting its
    findings, which is the one failure worse than a red gate: the check did not
    run to completion.

    Translating the WARN string alone would not cover the hit lines, so the
    stream is reconfigured instead -- the same shape ``super_agent/__init__``
    uses (reconfigure to UTF-8, ``backslashreplace`` as the last resort). A
    console that truly cannot draw a glyph gets an escape, never a traceback.

    Guarded twice: ``reconfigure`` is absent on a stream that is not a
    ``TextIOWrapper`` (a redirected pipe in some embeddings), and it can raise on
    a detached one. Neither case is a fault -- there is simply nothing to fix.
    """
    stream = sys.stdout
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    try:
        reconfigure(encoding="utf-8", errors="backslashreplace")
    except (OSError, ValueError):
        return


def main(argv=None, root: Path | None = None) -> int:
    _utf8_console()
    args = _parser().parse_args([] if argv is None else argv)
    root = ROOT if root is None else Path(root)
    files = tracked_files(root)
    hits = scan(root, args.refs)
    for warning in scan_remote_warnings(root):
        print("WARN " + warning)
    if hits:
        print(f"privacy gate: {len(hits)} hit(s) across {len(files)} files "
              f"(refs={args.refs})")
        for hit in hits:
            print("  " + hit)
        return 1
    print(f"privacy gate: clean ({len(files)} tracked files, 0 hits, "
          f"refs={args.refs})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
