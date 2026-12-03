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
    if project:
        path, _reason = project_file(project, environ=environ)
        if path is not None:
            found = _from_file(path, env_name)
            if found:
                return found, str(path)
    declared = env_file or agent_config.token_source()[1]
    if env_first:
        value = _from_env(env_name, environ)
        if value:
            return value, "env"
        if declared:
            found = _from_file(declared, env_name)
            if found:
                return found, str(declared)
    else:
        if declared:
            found = _from_file(declared, env_name)
            if found:
                return found, str(declared)
        value = _from_env(env_name, environ)
        if value:
            return value, "env"
    raise CredentialMissing(describe_missing(project, env_name, env_file,
                                             environ=environ))


def resolve_or_empty(project: str | None = None, **kw) -> tuple[str, str]:
    """像 :func:`resolve`，但三级全空时返回 ``("", "")``。

    给「仓库可能是公开的」调用方：匿名读在公开仓是合法行为，缺 token 不是错误。
    """
    try:
        return resolve(project, **kw)
    except CredentialMissing:
        return "", ""


def describe_missing(project: str | None, env_name: str,
                     env_file: str | None, *, environ=None) -> str:
    """全缺时的拒绝文本：点名项目与三条路径，一条不省（#182 判据 3）。"""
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
    return "\n".join(lines)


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
    found = _from_file(path, env_name)
    out["configured"] = bool(found)
    out["mask"] = mask(found)
    return out


def write(root, project: str, token_value: str, *, environ=None) -> Path:
    """把项目 token 写进该项目自己的文件，返回路径。只写不读回。

    写入前后都不返回、不记录值。文件以 ``0600`` 尝试收紧，做不到就抛
    :class:`CredentialRefused`：一个「以为收紧了其实没有」的凭据文件，
    比一个明说没能收紧的更危险。
    """
    value = str(token_value or "").strip()
    if not value:
        raise CredentialRefused("token 为空：要清空项目凭据请删文件，不要写空值"
                                "（空值会被读成「未配置」，与删除等价但留下误导）")
    path, reason = project_file(project, environ=environ)
    if path is None:
        raise CredentialRefused(f"凭据目录无法确定，未写入：{reason}")
    env_name = agent_config.token_source()[0]
    body = f"{env_name}={value}\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(body, encoding="utf-8")
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    except OSError as exc:
        try:
            temp.unlink()
        except OSError:
            # 临时文件不存在（写入就失败了）或已删除：两种都没有残留要清，
            # 而清理失败也不该盖住真正的写入原因。
            pass
        raise CredentialRefused(
            f"写不进 {_relative(path, root)}（{type(exc).__name__}: {exc}）") from None
    return path


def environment_name() -> str:
    """这次部署用的变量名（``github.token_env``，默认 ``GITHUB_TOKEN``）。"""
    return agent_config.token_source()[0]


def _from_env(env_name: str, environ) -> str:
    source = os.environ if environ is None else environ
    return (source.get(env_name) or "").strip()


def value_from_file(path, env_name: str) -> str:
    """The value of the ``<env_name>=`` line in ``path``; ``""`` when absent.

    Public because two readers ask it -- this module and
    :mod:`super_agent.github.token` -- and a second copy of "which line is the
    credential" is exactly the drift this module exists to remove.
    """
    return _from_file(path, env_name)


def _from_file(path, env_name: str) -> str:
    """``<env_name>=<value>`` 那一行的值；文件缺失或没有该行返回 ``""``。

    缺失与读不出都返回空是既有口径（``github/token.py`` 从 #134 起如此），
    这里不改：调用方区分「没有」与「读不出」靠的是 :func:`describe`，不是这个函数。
    """
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in raw.splitlines():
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
    "mask",
    "project_dir",
    "project_file",
    "project_key",
    "resolve",
    "resolve_or_empty",
    "value_from_file",
    "write",
]
