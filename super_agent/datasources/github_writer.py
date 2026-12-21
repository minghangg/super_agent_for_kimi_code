"""The GitHub write side as an :class:`IssueWriter` (P6-2).

What this wraps, and what it does not
-------------------------------------
``issue_transport`` + ``github/write_client`` already perform every write through
the one HTTP exit. This adapter names those operations in the protocol's verbs
(``comment`` / ``close`` / ``create`` / ``label``) and declares which of them it
implements, so a caller can ask "can this source write?" without guessing from a
method returning ``None``.

**Nothing is re-implemented.** The same ``issue_transport.call`` path, the same
token chain, the same ``SystemExit`` text on failure. A write that did not happen
still raises; a verb this writer does not declare raises
:class:`UnsupportedCapability` instead of answering with ``{}``/``0``.

Capabilities are per instance because the deployment decides: a project with no
credential can still read (public repo) but must not be handed a writer that
pretends it can comment.
"""
from __future__ import annotations

from pathlib import Path

from . import require_capability

#: The verbs this adapter implements, in the order :class:`IssueWriter` lists.
CAPABILITIES = ("comment", "close", "create", "label")


class GithubIssueWriter:
    """``IssueWriter`` over ``issue_transport``; a naming layer, not a second client.

    ``project`` is forwarded to every call so the credential is the project's own
    (#182): the same answer the read side got, from the same resolution chain.
    ``roles`` is the file the CLI loads for its user agent; omitted, the caller's
    transport defaults apply, exactly as they do today.
    """

    provider = "github"

    def __init__(self, repo: str, *, project: str = "", env_file=None,
                 table=None, default_roles=None, dry_run: bool = False,
                 capabilities=None) -> None:
        if not repo or "/" not in str(repo):
            raise ValueError("GithubIssueWriter 需要 owner/name 形式的 repo")
        self.repo = str(repo)
        self.project = str(project or "")
        self.env_file = env_file
        self.table = table
        self.default_roles = Path(default_roles) if default_roles else None
        self.dry_run = bool(dry_run)
        self.capabilities = tuple(CAPABILITIES if capabilities is None
                                  else capabilities)

    # ------------------------------------------------------------- plumbing
    def _call(self, method: str, path: str, payload: dict | None = None):
        from .. import issue_transport

        return issue_transport.call(
            method, path, payload, dry_run=self.dry_run,
            env_file=self.env_file, project=self.project or None,
            table=self.table, default_roles=self.default_roles)

    # ----------------------------------------------------------------- verbs
    def comment(self, issue: int, body: str) -> int:
        """Post one comment and return its id; raise when it did not land."""
        require_capability(self, "comment")
        out = self._call("POST", f"/repos/{self.repo}/issues/{int(issue)}/comments",
                         {"body": str(body)})
        if self.dry_run:
            return 0
        if not isinstance(out, dict) or out.get("id") is None:
            raise RuntimeError(
                f"评论没有返回 id（#{issue}）：write_client 回执里没有 id")
        return int(out["id"])

    def close(self, issue: int) -> None:
        """Close the issue; raise when the API did not answer with ``closed``."""
        require_capability(self, "close")
        out = self._call("PATCH", f"/repos/{self.repo}/issues/{int(issue)}",
                         {"state": "closed"})
        if self.dry_run:
            return
        if not isinstance(out, dict) or str(out.get("state") or "") != "closed":
            raise RuntimeError(f"关闭 #{issue} 未回执 state=closed")

    def create(self, title: str, body: str = "", *, labels=None) -> int:
        """Create an issue and return its number; raise when there is none."""
        require_capability(self, "create")
        payload: dict = {"title": str(title), "body": str(body)}
        if labels:
            payload["labels"] = list(labels)
        out = self._call("POST", f"/repos/{self.repo}/issues", payload)
        if self.dry_run:
            return 0
        if not isinstance(out, dict) or out.get("number") is None:
            raise RuntimeError("建单没有返回 number")
        return int(out["number"])

    def label(self, issue: int, name: str) -> None:
        """Add one label; raise when the API refused it."""
        require_capability(self, "label")
        self._call("POST", f"/repos/{self.repo}/issues/{int(issue)}/labels",
                   {"labels": [str(name)]})


__all__ = ["CAPABILITIES", "GithubIssueWriter"]
