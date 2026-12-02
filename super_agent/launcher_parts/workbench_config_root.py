"""Which root the page reads configuration and the password from (#194).

Why this module exists
----------------------
``launcher_parts/workbench_leg`` binds the page. The runtime root it was handed
(``store.root`` = ``<workbench>/data``) was also used as the **configuration**
root, so the login gate looked for ``<data>/config/workbench_ui.json`` — a path
nothing writes — while ``password_set`` wrote ``<workbench>/config/``. One
deployment, two answers about whether a password existed, and the page offered
「设置密码」 to an operator who had set one.

Two answers are needed and neither is derivable from the other:

* the **runtime** root (``store.root``) is where state lives: ``events.jsonl``,
  ``health.json``, the published URL. State pages keep reading it.
* the **workbench** root is where configuration lives. It resolves through the
  chain every other reader uses (:func:`super_agent.agent_config.root`), never by
  guessing a parent directory of the runtime root's name.

The split lives here rather than in the leg module because it is one question —
"which root reads configuration" — with its own migration story, and the leg
module is a binding/lifecycle subject. Names are short on purpose: the caller
reads ``config_root.resolve(store)`` and ``config_root.adopt(...)``.

A resolution failure answers ``(None, "")`` and the caller must not guess. A page
showing a *different* deployment's password state is worse than a page that says
it could not resolve one.
"""
from __future__ import annotations

from pathlib import Path

#: The password document, relative to the workbench root. Spelled here because
#: both the migrate-in and the duplicate check name it; the reader that parses it
#: is :mod:`super_agent.workbench_ui_auth`.
FILE_REL = ("config", "workbench_ui.json")


def resolve(store) -> tuple[object, str, str]:
    """``(workbench root, source, problem)`` the page reads configuration from.

    ``source`` is the word :func:`agent_config.root` answered with (``env``,
    ``named``, ``legacy``) or ``"inferred"`` when this function had to reverse it
    out of the runtime root, or ``""`` when nothing resolved.

    ``problem`` says why the root is ``None``. The two are **not** the same
    answer: a page that cannot name a root must refuse to serve (503) rather than
    fall through to "no password configured", which is what an unresolved root
    looks like when ``None`` reaches the gate unchanged (#194 QA P0-2). The caller
    keeps them apart; this function only reports.
    """
    from .. import agent_config
    from .. import workbench_root as root_mod

    try:
        resolved, source = agent_config.root()
    except (agent_config.AgentConfigError, root_mod.WorkbenchRootMissing) as exc:
        resolved, source, problem = None, "", str(exc)
    else:
        problem = ""
    if resolved is not None:
        return resolved, source, ""
    inferred = root_mod.infer_from_runtime(store.root, checkout=agent_config.CHECKOUT)
    if inferred is not None:
        return inferred, "inferred", ""
    return None, "", problem or (
        "工作台根未解析：$SAFKC_WORKBENCH 未设、配置里没有 engine.workbench_root，"
        "且运行态目录推不出工作台（缺 events.jsonl 或工作台标记）")


def adopt(store, workbench, report) -> str:
    """Adopt ``<data>/config/workbench_ui.json`` into the workbench; return a note.

    The defect left real copies behind: a deployment whose password was set while
    the gate read the runtime root has the file under ``<data>/config/``. Three
    outcomes, and the middle one is why this is not a blind move:

    * no stray copy -> nothing to say;
    * the workbench already has one -> keep it (that is the file ``password_set``
      writes) and only **delete** the stray when its bytes are identical, because
      then nothing is lost and 判据 4 asks for one source; a differing copy stays
      put and is named, so nobody's password is thrown away;
    * no workbench copy -> move the stray home.

    A move that cannot happen is a WARN, not a silent skip: the operator's next
    restart has to explain why the old password still does not work.
    """
    if workbench is None:
        return ""
    stray = store.root.joinpath(*FILE_REL)
    home = Path(workbench).joinpath(*FILE_REL)
    if not stray.is_file():
        return ""
    if home.exists():
        if not same_bytes(stray, home):
            note = (f"{stray} 与 {home} 内容不同，保留两者待人工核对；"
                    "登录密码以工作台根为准")
            report("config_conflict", note)
            return note
        try:
            stray.unlink()
        except OSError as exc:
            note = f"内容重复的 {stray} 删不掉（{type(exc).__name__}: {exc}）"
            report("cleanup_failed", note)
            return note
        note = f"已删除与 {home} 内容相同的临时件 {stray}（#194 判据 4）"
        report("config_duplicate_removed", note)
        return note
    try:
        home.parent.mkdir(parents=True, exist_ok=True)
        stray.replace(home)
    except OSError as exc:
        note = (f"迁移 {stray} → {home} 失败（{type(exc).__name__}: {exc}）；"
                "登录密码仍从工作台根读取")
        report("migrate_failed", note)
        return note
    note = f"已把 {stray} 迁移到 {home}（#194 迁移兼容）"
    report("config_migrated", note)
    return note


def same_bytes(left, right) -> bool:
    """Whether two files hold identical bytes; a read failure is **not** equal.

    Answering ``True`` on an I/O error would delete a password file on the
    strength of a failed comparison, so the uncertain answer is the safe one.
    """
    try:
        return Path(left).read_bytes() == Path(right).read_bytes()
    except OSError:
        return False


__all__ = ["FILE_REL", "adopt", "resolve", "same_bytes"]
