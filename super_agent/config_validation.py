"""Type and range rules for the numeric and boolean config fields (P1-2 A).

Why this module exists
----------------------
``config.validate`` grew one ``isinstance`` check per field, and the HTTP
client's policy was not checked at all: ``github.client.configure`` *coerced*
instead (``bool("false")`` → True, ``-1`` → 0, ``0`` → 1, ``int("abc")`` → the
shipped default). Coercion turns a configuration mistake into a policy nobody
chose, which no gate can see afterwards.

Two rules, one owner:

* **the shape** -- a real number is never a ``bool`` (``isinstance(True, int)``
  is True, so ``true`` used to pass every integer check), and a boolean is never
  ``"true"``;
* **the range** -- with the bounds stated once, next to the key.

``ConfigError`` lives here and is re-exported by :mod:`super_agent.config`, so
the class every caller already catches is the class this module raises. Nothing
here reads a file or an environment variable: it takes a dict and answers or
raises.

The bounds are **targets a deployment can meet**, not limits of the engine:
:data:`MAX_CONCURRENT_CAP` is where extra sockets stop buying throughput and
start spending rate limit, and :data:`MAX_CACHE_TTL_S` is a week -- longer is a
unit typo (milliseconds written as seconds).
"""
from __future__ import annotations

import difflib

from .config_defaults import ALLOWED_KEYS, COMMENT_PREFIX, PLUGIN_ENTRY_KEYS, PLUGIN_SECTION, DEFAULTS


class ConfigError(ValueError):
    """A configuration document that cannot be used. One class, one handler."""


#: Upper bound on the HTTP client's socket/semaphore cap.
MAX_CONCURRENT_CAP = 64

#: Upper bound on the ETag cache TTL: a week.
MAX_CACHE_TTL_S = 7 * 24 * 3600

#: The three fields :mod:`super_agent.github.client` reads. Named once so the
#: validator and ``client.configure`` cannot disagree about the set.
GITHUB_POLICY_KEYS = ("etag_cache", "local_cache_ttl_s", "max_concurrent")


def _is_number(value) -> bool:
    """A real number. ``bool`` is an ``int`` in Python and is never a number here."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def number(section: str, key: str, value, *, minimum=None, maximum=None,
           exclusive_minimum=None) -> None:
    """One numeric field: type, then range, with the full key path in the message."""
    name = f"{section}.{key}" if section else key
    if not _is_number(value):
        raise ConfigError(f"{name} must be a number, got {type(value).__name__} "
                          f"({value!r})")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value!r}")
    if exclusive_minimum is not None and value <= exclusive_minimum:
        raise ConfigError(f"{name} must be > {exclusive_minimum}, got {value!r}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be <= {maximum}, got {value!r}")


def integer(section: str, key: str, value, *, minimum=None, maximum=None) -> None:
    name = f"{section}.{key}" if section else key
    if not _is_int(value):
        raise ConfigError(f"{name} must be an integer, got {type(value).__name__} "
                          f"({value!r})")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value!r}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be <= {maximum}, got {value!r}")


def boolean(section: str, key: str, value) -> None:
    if not isinstance(value, bool):
        name = f"{section}.{key}" if section else key
        raise ConfigError(f"{name} must be a boolean, got {type(value).__name__} "
                          f"({value!r})")


def github_policy(github_cfg) -> dict:
    """The HTTP client policy, validated and normalised; raises ``ConfigError``.

    **One rule, two callers**: ``config.validate`` runs it at load time, so a bad
    value never reaches a run, and ``github.client.configure`` runs it again for
    callers that hand it a section directly (tests, the reporter leg). A second
    copy of these bounds in the client is how "config says 0" and "client says
    1" came to be two answers to one question.

    ``etag_cache`` is a real boolean; the TTL is seconds and may be 0
    (revalidate every time); ``max_concurrent`` is at least 1 and at most
    :data:`MAX_CONCURRENT_CAP`.
    """
    section = dict(github_cfg or {})
    defaults = DEFAULTS["github"]
    out = {}
    etag = section.get("etag_cache", defaults["etag_cache"])
    boolean("github", "etag_cache", etag)
    out["etag_cache"] = etag

    ttl = section.get("local_cache_ttl_s", defaults["local_cache_ttl_s"])
    number("github", "local_cache_ttl_s", ttl, minimum=0,
           maximum=MAX_CACHE_TTL_S)
    out["local_cache_ttl_s"] = float(ttl)

    cap = section.get("max_concurrent", defaults["max_concurrent"])
    integer("github", "max_concurrent", cap, minimum=1,
            maximum=MAX_CONCURRENT_CAP)
    out["max_concurrent"] = int(cap)
    return out


def validate_numbers(cfg: dict) -> None:
    """Type and range for the numeric and boolean fields the engine reads.

    ``config.validate`` already refused a few of these; the ones here are the
    fields that used to be *coerced* further down (``github.max_concurrent`` in
    the HTTP client, ``bus.port`` in ``cli._bus``) or that had no check at all.
    Refusing at load time is what makes the failure name the config key instead
    of surfacing as an ``int('abc')`` traceback mid-round.

    Every message carries the full path (``github.max_concurrent``) because that
    is the string a reader greps for.
    """
    from . import listener_config

    listener_config.validate(cfg)
    github = cfg.get("github") or {}
    if not isinstance(github, dict):
        raise ConfigError("github must be an object")
    github_policy(github)
    number("github", "poll_interval_s",
           github.get("poll_interval_s", DEFAULTS["github"]["poll_interval_s"]),
           exclusive_minimum=0)
    for key in ("max_issues", "max_comments_per_issue"):
        if key in github:
            integer("github", key, github[key], minimum=1)
    if "delivery_recovery_every" in github:
        # 0/1 both mean "every round" (see the default's comment), so the range
        # starts at 0 rather than 1.
        integer("github", "delivery_recovery_every",
                github["delivery_recovery_every"], minimum=0)

    bus = cfg.get("bus")
    if bus is not None:
        if not isinstance(bus, dict):
            raise ConfigError("bus must be an object")
        if "port" in bus:
            integer("bus", "port", bus["port"], minimum=1, maximum=65535)
        if "timeout_s" in bus:
            number("bus", "timeout_s", bus["timeout_s"], exclusive_minimum=0)

    store = cfg.get("store") or {}
    for key in ("max_event_lines", "max_outbox_lines"):
        val = store.get(key)
        if not _is_int(val) or val < 10:
            raise ConfigError(f"store.{key} must be an integer >= 10")
    if "outbox_stale_s" in store:
        number("store", "outbox_stale_s", store["outbox_stale_s"],
               exclusive_minimum=0)

    engine = cfg.get("engine") or {}
    if "at_question_port" in engine:
        integer("engine", "at_question_port", engine["at_question_port"],
                minimum=1, maximum=65535)
    if "cooldown_s" in engine:
        number("engine", "cooldown_s", engine["cooldown_s"], minimum=0)
    if "at_question_page" in engine and not isinstance(engine["at_question_page"], str):
        raise ConfigError("engine.at_question_page must be a string")


def _close_name(name: str, known) -> str:
    """``"，是否指 X"`` when one declared key is a near miss, else ``""``.

    ``workbench_ui.prot`` is the measured case: one letter short of ``port``,
    and a message that only lists every legal key makes the reader diff it by
    eye. Cheap on purpose -- a single-character difference or a prefix match --
    because a clever guesser that is wrong is worse than no guess.
    """
    low = name.lower()
    close = difflib.get_close_matches(low, sorted(known), n=1, cutoff=0.6)
    return f"，是否指 {close[0]}" if close else ""


def _unknown(section: str, key: str, known) -> ConfigError:
    path = f"{section}.{key}" if section else key
    hint = _close_name(key, known)
    listed = ", ".join(sorted(known)) if known else "（无）"
    return ConfigError(f"未知配置键 {path}{hint}；该段允许：{listed}")


def _plugin_problem(providers) -> str:
    """Why ``sources`` is not a provider table; ``""`` when it is.

    ``sources.<provider>.options`` is the **only** free-form namespace: a source
    plugin keeps its own settings there and the engine cannot know their names.
    What stays checked is the shape around it, so "any key is accepted here"
    cannot quietly become "any key is accepted anywhere".
    """
    if not isinstance(providers, dict):
        return f"{PLUGIN_SECTION} must be an object of provider -> entry"
    for name, entry in providers.items():
        if str(name).startswith(COMMENT_PREFIX):
            continue
        if not isinstance(entry, dict):
            return f"{PLUGIN_SECTION}.{name} must be an object"
        for key in entry:
            if str(key).startswith(COMMENT_PREFIX):
                continue
            if key not in PLUGIN_ENTRY_KEYS:
                return (f"未知配置键 {PLUGIN_SECTION}.{name}.{key}；插件只在 "
                        f"{PLUGIN_SECTION}.<provider>.options 下放自有键")
        options = entry.get("options")
        if options is not None and not isinstance(options, dict):
            return f"{PLUGIN_SECTION}.{name}.options must be an object"
    return ""


def validate_keys(cfg: dict) -> None:
    """Refuse every key no module reads, naming the full path (P1-2 B).

    The rule is a **registry**, not a list of known typos: a key that is not in
    :data:`~super_agent.config_defaults.ALLOWED_KEYS` is refused wherever it
    appears, so a new typo needs no new check. Two exemptions, both explicit:
    a leading underscore (the sample files' ``_comment`` keys) and the plugin
    namespace :func:`_plugin_problem` describes.

    Refusing here is what makes the failure happen before a run instead of
    after: an unknown key used to be merged, validated by nobody, and then
    silently ignored by every reader.
    """
    if not isinstance(cfg, dict):
        raise ConfigError("config must be an object")
    for key, value in cfg.items():
        if str(key).startswith(COMMENT_PREFIX):
            continue
        if key == PLUGIN_SECTION:
            problem = _plugin_problem(value)
            if problem:
                raise ConfigError(problem)
            continue
        if key not in ALLOWED_KEYS[""]:
            raise _unknown("", str(key), ALLOWED_KEYS[""])
        allowed = ALLOWED_KEYS.get(str(key))
        if allowed is None or not isinstance(value, dict):
            continue
        for sub in value:
            if str(sub).startswith(COMMENT_PREFIX):
                continue
            if sub not in allowed:
                raise _unknown(str(key), str(sub), allowed)
            nested = ALLOWED_KEYS.get(f"{key}.{sub}")
            if nested is not None and isinstance(value[sub], dict):
                for deep in value[sub]:
                    if str(deep).startswith(COMMENT_PREFIX):
                        continue
                    if deep not in nested:
                        raise _unknown(f"{key}.{sub}", str(deep), nested)


__all__ = [
    "GITHUB_POLICY_KEYS",
    "MAX_CACHE_TTL_S",
    "MAX_CONCURRENT_CAP",
    "ConfigError",
    "boolean",
    "github_policy",
    "integer",
    "number",
    "validate_keys",
    "validate_numbers",
]
