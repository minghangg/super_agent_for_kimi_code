"""Where the GitHub token comes from: the project file, then the file, then the env.

Why this module exists (#134 regression, 2026-11-25): the new ``github`` package
read ``os.environ["GITHUB_TOKEN"]`` and nothing else. The engine is started by a
scheduled task, whose environment has no such variable, so every authenticated
read became an anonymous one -- and GitHub answers an anonymous request for a
private repository with **404, not 403**. The engine read that as "this issue
cannot be read", paused the thread, and never processed another comment on it:
QA passes and PM escalations sat unread for hours while the engine reported
itself healthy.

``issue_cli`` already had the full chain (env, then the file named by
``agent_config``). This module is that chain, in one place, so the read path and
the write path cannot drift apart again.

Since #182 the resolution itself lives in :mod:`super_agent.github.credential`,
shared with ``issue_cli``, so the CLI and the engine cannot disagree about which
credential one project uses. This module keeps its own **order** on purpose
(below) and its own exception type, which the engine reports with its own code.

The value is never printed. Callers that want to log which source won ask
:func:`token_origin`, which returns a name like ``"env"`` or a path, never the
secret.
"""
from __future__ import annotations

from .. import agent_config


class TokenMissing(RuntimeError):
    """No token in the environment and none readable from the configured file."""


def read_token(env_file: str | None = None, *, project: str | None = None) -> str:
    """The token value: ``project``'s file, then the file, then ``$<env_name>``.

    Raises :class:`TokenMissing` rather than returning ``""``: an empty token
    silently downgrades every request to anonymous, which is the failure this
    module exists to prevent. A caller that genuinely wants anonymous access
    uses :func:`read_token_or_empty`.
    """
    return _read(env_file, allow_empty=False, project=project)


def read_token_or_empty(env_file: str | None = None, *,
                        project: str | None = None) -> str:
    """Like :func:`read_token`, but returns ``""`` when nothing is configured.

    For callers whose repository may legitimately be public: an anonymous read
    works there, so a missing token is not an error.
    """
    return _read(env_file, allow_empty=True, project=project)


def _read(env_file: str | None, *, allow_empty: bool,
          project: str | None = None) -> str:
    """File first, environment second -- the reverse of the CLI, on purpose.

    #182 adds the project's own file ahead of both. The two orders below stay as
    they were: the engine is launched by a scheduled task and cannot verify that
    ``$GITHUB_TOKEN`` survived the handoff, while a 93-character value in the
    configured file is a fact. A project credential is strictly more specific, so
    it wins over both, and a deployment without one reads exactly what it did.
    """
    from . import credential as credential_mod

    env_name, _default_file = agent_config.token_source()
    try:
        value, _origin = credential_mod.resolve(
            project, env_file=env_file, env_name=env_name, env_first=False)
    except credential_mod.CredentialMissing as exc:
        if allow_empty:
            return ""
        raise TokenMissing(str(exc)) from None
    return value


def token_origin(env_file: str | None = None, *,
                 project: str | None = None) -> str:
    """The file path, "env", or "" -- never the value itself."""
    from . import credential as credential_mod

    try:
        _value, origin = credential_mod.resolve(
            project, env_file=env_file, env_first=False)
    except credential_mod.CredentialMissing:
        return ""
    return origin


def _from_file(path: str, env_name: str) -> str:
    """The one line matching ``env_name``; ``""`` when absent or unreadable."""
    from . import credential as credential_mod

    return credential_mod.value_from_file(path, env_name)
