"""Resolving an allowlist key to the GitHub project table's ``owner/repo``.

Why this module (#185 r5)
-------------------------
One deployment names a project twice: ``gh_projects.json`` keys the name
``issue_cli`` resolves, and ``allowlist.json`` keys the deployment's own short
name. A caller that only held the second one (``pm_dispatch``'s record) was
refused with ``未知项目`` -- and the fix belongs **once**, here, not as a copy in
every caller (SR 7343143690).

The join is the ``repo`` both tables carry, never a name in code (#166 hard
constraint 2). Four answers, and the last three are refusals rather than guesses:

* the matching table value;
* no allowlist file / an unreadable one;
* a key the allowlist does not hold;
* a key whose repo the project table does not hold.

Every refusal says **which** file was read and which key was looked for, because
"cannot map" and "no such project" need different next actions and a shared
message cannot serve both.

Split out of ``issue_cli`` so that module's growth for #185 stays one function
call: it is already far over the 300-line target, and adding the walk there
would make the next reader pay for this one's convenience.
"""
from __future__ import annotations

from pathlib import Path


def repo_from_allowlist(key: str, projects: dict, path: Path,
                        loader) -> tuple[str, str]:
    """``(repo, tried)`` -- the second hop: allowlist key -> repo -> table entry.

    ``loader`` takes a :class:`Path` and returns an object with ``.data`` (the
    parsed allowlist); it is passed in so this module stays free of the import
    graph that builds it, and so a test can drive it with two real files.

    ``path`` is already resolved by the caller -- the default-chain question
    ("which allowlist applies?") is answered in one place, and repeating it here
    is how two readers come to disagree.
    """
    tried = f"allowlist 也没有这个键：{path}"
    if not path.is_file():
        return "", f"allowlist 不存在：{path}"
    try:
        tree = loader(path)
    except Exception as exc:      # noqa: BLE001  a bad table is one refusal
        return "", f"allowlist 读不出（{type(exc).__name__}: {exc}）"
    entries = (getattr(tree, "data", None) or {}).get("projects") or {}
    entry = entries.get(key) or {}
    wanted = str(entry.get("repo") or "").strip().lower()
    if not wanted:
        known = "/".join(sorted(entries))
        return "", f"allowlist 里没有键 {key!r}（现有键：{known}）：{path}"
    for value in projects.values():
        if str(value).strip().lower() == wanted:
            return str(value), tried
    return "", f"allowlist 键 {key!r} 指向 repo={wanted}，项目表里没有这一项"
