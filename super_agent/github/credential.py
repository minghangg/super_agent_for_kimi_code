"""Which GitHub credential one project uses, and where it lives (#182).

Why this module exists
----------------------
W8 的需求原话：「要在工作台内对每个 github 项目可以配置不同的 gh 密钥——新用户可能用多账户的 gh 和 git 密钥」。
在它之前 token 是**全局单份**，而且两条入口各写了一套顺序：

* :mod:`super_agent.github.token`（引擎）—— 配置文件优先，环境变量兜底（#134 的回归修法：
  计划任务不继承环境）；
* :func:`super_agent.issue_transport.token`（CLI）—— 环境变量优先，再 ``--env-file``，
  再配置声明的文件。

两套顺序各有理由，所以这里**不统一谁先谁后**，只把「项目级」插到两者前面：
项目凭据是「这个项目用哪把钥匙」，它比全局凭据更具体，任何调用方都该先看它。
调用方原顺序原样保留（``env_first`` 参数），因此**没有项目级凭据时现网行为一字不变**。

三级来源，逐级回落，全缺时报错点名项目与三条路径（#155 原则：不猜）：

1. ``<凭据目录>/projects/<项目键>.env`` —— 项目专属；
2. ``--env-file`` 或配置声明的 ``github.token_file``；
3. 环境变量 ``GITHUB_TOKEN``（名字来自 ``github.token_env``）。

值永不返回给页面：:func:`describe` 只给「已配置／未配置 ＋ 尾 4 位」，
:func:`write` 只写不读回。这是 #182 判据 2，也是与 #179「导出含凭据但页面不回显」的分界。
"""
from __future__ import annotations

import os
from pathlib import Path

from .. import agent_config, credential_ref

#: 项目凭据所在的子目录名。它是 ``auth/projects/<项目键>.env`` 的那一节，
#: 单独成常量是因为写入方、读取方与页面提示必须拼出同一个名字。
PROJECT_DIR = "projects"

#: 项目键的规则只有一份，在 :mod:`super_agent.credential_ref`：allowlist 校验
#: 与这里读文件必须拒绝同一批键，两份规则就是「存得进、读不出」。这里只重新导出。
KEY_RE = credential_ref.KEY_RE

#: 掩码的前缀串。只露尾 4 位——足够让操作者确认「换的是这一把」，
#: 不足以重建任何一把。
MASK_PREFIX = "****"

#: 凭据文件的行尾。单独成常量是为了让「一个换行」不必写成转义序列——上一次
#: 直接写 ``"\n"`` 时，编辑工具把它展开成了真正的换行，文件当场语法错误。
NEWLINE = chr(10)


class CredentialMissing(RuntimeError):
    """三级来源都读不出 token。消息点名项目与三条路径，永不带值。"""


#: 与 :mod:`super_agent.credential_ref` 是同一个异常类：一次违规只有一个类型，
#: 调用方 ``except`` 哪一个都接得住（两份类会让「拒绝」漏过其中一方的 except）。
CredentialRefused = credential_ref.CredentialRefError


def project_key(project: str) -> str:
    """项目键的规范形；不合规抛 :class:`CredentialRefused`。

    只做「转小写 ＋ 去空白」，不做字符替换：一个需要清洗才能用的名字，
    说明它不是项目键（可能是 repo 名或路径），拒绝比猜安全。
    """
    return credential_ref.normalize(project)


def project_dir(environ=None) -> tuple[Path | None, str]:
    """``(凭据目录, 说明)``；无法确定时目录为 ``None``、说明给出原因。

    三处来源，按具体程度排序：

    1. ``github.project_credentials_dir`` —— 部署显式声明，最高优先；
    2. 声明的 ``github.token_file`` 的**同级** ``projects/`` 目录 —— 全局凭据在哪，
       项目凭据就在它旁边的 ``projects/``，跟着部署一起搬，不用第二处配置；
    3. 工作台根下的 ``auth/projects`` —— 什么都没声明时的默认位置。

    第 2 条只在全局路径是**绝对**时成立：相对值当前由各调用方按自己的 cwd 解析
    （这是既有行为，本单不改），在这里拿它推目录会随 cwd 漂移。
    """
    declared = str(agent_config.get("github.project_credentials_dir") or "").strip()
    if declared:
        return Path(os.path.expanduser(declared)), "github.project_credentials_dir"
    _env_name, token_file = agent_config.token_source()
    if token_file and Path(token_file).is_absolute():
        return Path(token_file).parent / PROJECT_DIR, "github.token_file 的同级目录"
    try:
        root, _source = agent_config.root()
    except Exception as exc:      # noqa: BLE001 这里只回答「目录在哪」，报错要带原因
        return None, f"工作台根无法解析（{type(exc).__name__}: {exc}）"
    return Path(root) / "auth" / PROJECT_DIR, "工作台根下的 auth/projects"


def project_file(project: str, *, environ=None) -> tuple[Path | None, str]:
    """``(该项目的凭据文件, 说明)``。键不合规会抛 :class:`CredentialRefused`。"""
    key = project_key(project)
    base, reason = project_dir(environ=environ)
    if base is None:
        return None, reason
    return base / f"{key}.env", reason


def resolve(project: str | None = None, *, env_file: str | None = None,
            env_name: str | None = None, env_first: bool = False,
            environ=None) -> tuple[str, str]:
    """``(值, 来源)``。来源是路径或 ``"env"``，永不是值本身。

    ``env_first`` 交给调用方决定它原有的顺序（见模块说明）：``True`` 时先看环境变量，
    再 ``env_file``／声明的文件；``False`` 时反过来。项目级始终最先。
    """
    env_name = env_name or agent_config.token_source()[0]
    unreadable: list[str] = []
    if project:
        path, _reason = project_file(project, environ=environ)
        if path is not None:
            found, problem = probe(path, env_name)
            if found:
                return found, str(path)
            if problem:
                # A project credential that exists but cannot be read must **not**
                # fall through to the global token: the operator configured this
                # project to use its own key, and answering with somebody else's is
                # the failure this whole ticket exists to prevent (#182 QA P0-2).
                # Raising here rather than recording and continuing is the whole
                # point: a recorded reason plus a global token is still "silently
                # used another account", which is what QA reproduced.
                raise CredentialMissing(describe_missing(
                    project, env_name, env_file, environ=environ,
                    unreadable=[problem]))
    declared = env_file or agent_config.token_source()[1]
    if env_first:
        value = _from_env(env_name, environ)
        if value:
            return value, "env"
        found, problem = _read_declared(declared, env_name)
        if found:
            return found, str(declared)
        if problem:
            unreadable.append(problem)
    else:
        found, problem = _read_declared(declared, env_name)
        if found:
            return found, str(declared)
        if problem:
            unreadable.append(problem)
        value = _from_env(env_name, environ)
        if value:
            return value, "env"
    raise CredentialMissing(describe_missing(project, env_name, env_file,
                                             environ=environ,
                                             unreadable=unreadable))


def resolve_or_empty(project: str | None = None, **kw) -> tuple[str, str]:
    """像 :func:`resolve`，但三级全空时返回 ``("", "")``。

    给「仓库可能是公开的」调用方：匿名读在公开仓是合法行为，缺 token 不是错误。
    """
    try:
        return resolve(project, **kw)
    except CredentialMissing:
        return "", ""


def describe_missing(project: str | None, env_name: str,
                     env_file: str | None, *, environ=None,
                     unreadable=None) -> str:
    """全缺时的拒绝文本：点名项目与三条路径，一条不省（#182 判据 3）。

    ``unreadable`` 是沿途「存在但读不出」的原因。有它时必须写进文本：否则
    操作者看到的是「三级都为空」，而磁盘上明明有一个文件——那会把「权限／编码」
    报成「没配」，这份报错就成了误导。
    """
    key = ""
    path_note = ""
    if project:
        key = str(project).strip()
        try:
            path, reason = project_file(key, environ=environ)
        except CredentialRefused as exc:
            path, reason = None, str(exc)
        path_note = f"{path}（{reason}）" if path is not None else f"无法确定（{reason}）"
    declared = env_file or agent_config.token_source()[1]
    lines = [f"找不到 {env_name}"
             + (f"（项目 {key}）" if key else "") + "：三级来源都为空"]
    if key:
        lines.append(f"  1. 项目级：{path_note}")
    lines.append(f"  {'2' if key else '1'}. 文件：{declared or '未配置 github.token_file'}")
    lines.append(f"  {'3' if key else '2'}. 环境变量：${env_name} 未设置")
    for note in unreadable or []:
        lines.append(f"  ! {note}")
    return "\n".join(lines)


def _read_declared(declared: str | None, env_name: str) -> tuple[str, str]:
    """``(值, 问题)`` for the file the config declares; ``("", "")`` when none."""
    if not declared:
        return "", ""
    return probe(declared, env_name)


def mask(value: str) -> str:
    """``****`` ＋ 尾 4 位；空值返回空串（未配置与已配置必须分得开）。"""
    text = str(value or "")
    if not text:
        return ""
    return MASK_PREFIX + (text[-4:] if len(text) > 4 else "")


def describe(root, project: str, *, environ=None) -> dict:
    """一个项目的凭据状态：只有「已配置／未配置 ＋ 掩码」，没有值。

    读值只为算尾 4 位，读完即弃；返回体与返回值都不含它。
    """
    out = {"project": str(project or ""), "configured": False, "mask": "",
           "path": "", "problem": ""}
    try:
        path, reason = project_file(project, environ=environ)
    except CredentialRefused as exc:
        out["problem"] = str(exc)
        return out
    if path is None:
        out["problem"] = f"凭据目录无法确定：{reason}"
        return out
    out["path"] = _relative(path, root)
    env_name = agent_config.token_source()[0]
    found, problem = probe(path, env_name)
    out["configured"] = bool(found)
    out["mask"] = mask(found)
    # 「读不出」与「未配置」是两行不同的答案（本模块与页面模块都把它写成契约）。
    # 返回 problem 而不是让它变成 configured=False 且 problem=""，正是 QA P0-2。
    out["problem"] = problem
    return out


def file_text(token_value: str, *, env_name: str | None = None) -> str:
    """凭据文件的**唯一**字节构造：``<变量名>=<值>`` 加一个换行。

    写路径只有一处真正落盘（配置中心的快照事务），但「文件长什么样」必须只有一份：
    读取侧靠 ``startswith("<变量名>=")`` 认出那一行，多一个空格、少一个换行、
    换一种引号，文件就会写得进却读不出来。所以拼串留在这里，写事务调它（#182 QA P1-2）。
    """
    name = env_name or environment_name()
    return name + "=" + str(token_value or "").strip() + NEWLINE


def write_project_file(path, token_value: str, *, env_name: str | None = None) -> None:
    """把 ``file_text`` 的字节写到 ``path``，原子替换并尝试 ``0600``。

    **只给测试与一次性脚本用**：生产写入走配置中心的
    ``project_credential_set`` → ``multiwrite.write_many``，因为那里有快照与回滚。
    这个函数存在的价值是不让「怎么写一个凭据文件」在测试里再写一遍——两份实现
    正是 QA P1-2 指出的形态。
    """
    value = str(token_value or "").strip()
    if not value:
        raise CredentialRefused("token 为空：要清空项目凭据请删文件，不要写空值"
                                "（空值会被读成「未配置」，与删除等价但留下误导）")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    try:
        temp.write_text(file_text(value, env_name=env_name), encoding="utf-8")
        os.chmod(temp, 0o600)
        os.replace(temp, target)
    except OSError as exc:
        try:
            temp.unlink()
        except OSError:
            # 临时文件不存在（写入就失败了）或已删除：两种都没有残留要清，
            # 而清理失败也不该盖住真正的写入原因。
            pass
        raise CredentialRefused(
            f"写不进 {target.name}（{type(exc).__name__}: {exc}）") from None


def environment_name() -> str:
    """这次部署用的变量名（``github.token_env``，默认 ``GITHUB_TOKEN``）。"""
    return agent_config.token_source()[0]


def _from_env(env_name: str, environ) -> str:
    source = os.environ if environ is None else environ
    return (source.get(env_name) or "").strip()


def value_from_file(path, env_name: str) -> str:
    """The value of the ``<env_name>=`` line in ``path``; ``""`` when absent.

    Public because two readers ask it -- this module and
    :mod:`super_agent.github.token`. It answers **only** "what is the value", so a
    file it cannot decode also reads as ``""``: callers that must tell "absent"
    from "unreadable" ask :func:`probe`, which returns the reason (#182 QA P0-1).
    Collapsing the two here is safe precisely because the reporting path does not
    use this function.
    """
    return _from_file(path, env_name)[0]


def probe(path, env_name: str) -> tuple[str, str]:
    """``(值, 问题)``：读不出的原因单独返回，不压成空值（#182 QA P0-1／P0-2）。

    「没有这一行」与「读不出这个文件」是不同的答案，调用方必须分得开
    （``fail_loud.md`` §三判据）。四类读不出都归到 ``problem``：

    * 路径存在但不是文件（目录、断掉的符号链接）；
    * 打开被拒（权限）；
    * 内容解不出 UTF-8 —— **PowerShell 5.1 的 ``>`` 默认写 UTF-16LE**，而
      ``docs/auth.md`` 正是教用户用 shell 建这个文件，所以这不是臆想的形态；
    * 文件不存在 —— 这一条 ``problem`` 为空，因为「没有」就是「没有」。

    ``problem`` 的文本不带值，只带类型与路径，页面直接显示它。
    """
    target = Path(path)
    if not target.exists():
        return "", ""
    if not target.is_file():
        return "", f"{target.name} 存在但不是普通文件（目录或断链）：读不出凭据"
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return "", (f"{target.name} 读不出（{type(exc).__name__}: {exc}）；"
                    "凭据文件应是 UTF-8，PowerShell 5.1 的 `>` 默认写 UTF-16")
    return _parse(raw, env_name), ""


def _from_file(path, env_name: str) -> tuple[str, str]:
    """``(值, 问题)``; the one reader every lookup goes through.

    Kept private and tuple-returning so no caller can accidentally receive a bare
    ``""`` for a file that is present but unreadable -- that collapse is exactly
    what produced QA P0-1 and P0-2.
    """
    return probe(path, env_name)


def _parse(raw: str, env_name: str) -> str:
    """The value of the first ``<env_name>=`` line; ``""`` when there is none.

    A UTF-8 BOM is stripped: Notepad and several editors add one, and a BOM makes
    the first key read as ``﻿GITHUB_TOKEN`` -- a file that looks right and
    matches nothing.
    """
    for line in raw.lstrip("﻿").splitlines():
        if line.startswith(f"{env_name}="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _relative(path: Path, root) -> str:
    """``path`` 相对工作台根的 ``/`` 形式；不在根下时给文件名。

    响应体只该出现相对路径：绝对路径会把部署目录写进页面与截图（#179 的同一条口径）。
    """
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except (ValueError, OSError):
        return Path(path).name


__all__ = [
    "KEY_RE",
    "MASK_PREFIX",
    "PROJECT_DIR",
    "CredentialMissing",
    "CredentialRefused",
    "describe",
    "describe_missing",
    "environment_name",
    "file_text",
    "mask",
    "project_dir",
    "project_file",
    "project_key",
    "resolve",
    "resolve_or_empty",
    "value_from_file",
    "write_project_file",
]
