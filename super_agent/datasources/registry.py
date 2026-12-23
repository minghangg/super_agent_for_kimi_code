"""The source registry: one provider name in, one IssueSource out (P6-2).

Why a registry and not a branch
-------------------------------
Before this module, "which source" was decided by ``github.source.build(cfg)``
reading ``github.source`` and returning one of four classes. That is a second
decision point next to the protocol, and a second provider would have to edit
it - the precise "Engine/Controller grows a branch per source" failure P6-2
removes.

Here a provider registers a **factory**, and callers ask
:func:`build_reader`/:func:`build_writer` by name. A new source is one registry
entry plus one adapter file; nothing that calls the registry changes.

What is registered
------------------
``github``   the production source. The factory wraps ``LiveSource`` (or
             ``CachedLiveSource`` when a cache root is supplied) in
             :class:`super_agent.datasources.GithubIssueSource`, so the read
             side answers P6-1's structured shapes without re-implementing
             pagination, ETag or token resolution.
``fixture``  the local JSON backend, for tests and offline replays. It is a
             registry entry on purpose: a test that goes through the registry is
             the proof that a second source needs no engine change.

There is **no** ``obsidian`` entry. The migration document uses Obsidian as the
worked example of *how* to add one; an entry here would claim it is available.

The cache belongs to the project, not to the machine
----------------------------------------------------
``cache_root`` is an option on the github factory. A project process passes its
own ``<runtime_root>/github_cache``; omitted, the legacy global
``<engine-state>/github_cache`` is used, which is what the pre-P6-2 code did and
is kept for the single-project path. One shared cache across a fleet is the
"one index for every project" shape P5 removed.
"""
from __future__ import annotations

from pathlib import Path

from . import GithubIssueSource, IssueListing, PageResult, UnsupportedCapability
from .github_writer import GithubIssueWriter

#: Reader factories: ``name -> build(options) -> IssueSource-shaped object``.
READERS: dict = {}

#: Writer factories: ``name -> build(options) -> IssueWriter-shaped object``.
WRITERS: dict = {}

#: Every provider name the registry knows. Assert the absence of others in tests.
PROVIDERS: tuple = ("github", "fixture")

#: Options a provider declares as **path** values: config-package import rewrites
#: only these leaves (``credential_ref`` and other pointers are left alone).
PATH_OPTIONS: dict = {
    "github": frozenset({"cache_root", "fixture"}),
    "fixture": frozenset({"fixture", "path"}),
}


def path_options(provider: str) -> frozenset:
    """The option keys ``provider`` declares as paths (empty when none)."""
    return PATH_OPTIONS.get(str(provider or "").strip().lower(), frozenset())


def register(provider: str, *, reader, writer=None, paths=()) -> None:
    """Add one provider. Re-registering replaces it, so a test can stand in."""
    name = str(provider).strip().lower()
    if not name:
        raise ValueError("provider 名不能为空")
    if not callable(reader):
        raise TypeError("reader 必须是可调用的工厂")
    if writer is not None and not callable(writer):
        raise TypeError("writer 必须是可调用的工厂")
    READERS[name] = reader
    if writer is not None:
        WRITERS[name] = writer
    if paths:
        PATH_OPTIONS[name] = frozenset(str(key) for key in paths)


def providers() -> tuple:
    return tuple(sorted(READERS))


def build_reader(provider: str, **options):
    """The read side for ``provider``; unknown providers are refused by name."""
    factory = READERS.get(str(provider or "").strip().lower())
    if factory is None:
        raise UnsupportedCapability(str(provider or ""), "issue_source")
    return factory(**options)


def build_writer(provider: str, **options):
    """The write side for ``provider``; no writer is not the same as no reader."""
    factory = WRITERS.get(str(provider or "").strip().lower())
    if factory is None:
        raise UnsupportedCapability(str(provider or ""), "issue_writer")
    return factory(**options)


# ------------------------------------------------------------------ github
def _github_reader(*, repo: str = "", token: str | None = None,
                   fixture: str = "", source: str = "live",
                   cache_root=None, ttl_s: float = 300.0,
                   on_hold_labels=()):
    """``github`` reads: the existing backends, wrapped, never rewritten.

    ``source="fixture"`` is how a deployment (and the compatibility tests)
    exercise the same path with a local file. The cache wrapper is applied only
    when a root is named - the legacy global root is reached through
    ``CachedLiveSource``'s own default, which this factory never overrides.
    """
    from ..github import source as gh

    if str(source).lower() == "fixture":
        return GithubIssueSource(gh.FixtureSource(
            fixture, on_hold_labels=tuple(on_hold_labels or ())))
    live = gh.LiveSource(repo, token=token, on_hold_labels=list(on_hold_labels or ()))
    if cache_root is not None:
        from ..github.cached import CachedLiveSource

        live = CachedLiveSource(live, ttl_s=ttl_s, root=Path(cache_root))
    return GithubIssueSource(live)


def _github_writer(*, repo: str = "", project: str = "", env_file=None,
                   table=None, default_roles=None, dry_run: bool = False,
                   capabilities=None):
    return GithubIssueWriter(repo, project=project, env_file=env_file,
                             table=table, default_roles=default_roles,
                             dry_run=dry_run, capabilities=capabilities)


# ----------------------------------------------------------------- fixture
def _fixture_reader(*, fixture: str = "", path: str = "", on_hold_labels=()):
    from ..github import source as gh

    return GithubIssueSource(gh.FixtureSource(
        fixture or path, on_hold_labels=tuple(on_hold_labels or ())))


def project_reader(spec, runtime_root, *, token: str | None = None,
                   source: str = "live", ttl_s: float = 300.0):
    """The reader one project process uses, with a **project-owned** cache.

    This is the only place a project process asks for a source (P6-2 §3). The
    cache root is ``<runtime_root>/github_cache``: two projects sharing one
    ``github_cache`` is the "one index for every project" defect, so the path is
    derived from the project's own runtime root and can be overridden by the
    deployment's ``sources.github.options``.
    """
    options = dict(getattr(spec, "source_options", None) or {})
    cache_root = options.pop("cache_root", None)
    if cache_root is None:
        cache_root = Path(runtime_root) / CACHE_DIR_NAME
    provider = str(getattr(spec, "source_provider", "") or "github")
    fixture = str(options.pop("fixture", "") or "")
    wanted = str(options.pop("source", source) or source)
    if str(wanted).lower() == "fixture" and fixture:
        return build_reader("fixture", fixture=fixture,
                            on_hold_labels=options.pop("on_hold_labels", ()))
    return build_reader(provider, repo=str(getattr(spec, "repo", "") or ""),
                        token=token, cache_root=cache_root, ttl_s=ttl_s,
                        on_hold_labels=options.pop("on_hold_labels", ()),
                        **options)


def project_source(spec, runtime_root, *, token=None, token_getter=None,
                   source: str = "live", ttl_s: float = 300.0):
    """A project process's reader, resolved here so callers need one import.

    ``token_getter`` is the project's credential reader (``project_process.
    project_token``); it is only called for a live provider - a fixture project
    must not read a credential at all. Passing ``token`` skips the getter.
    """
    fixture = str((getattr(spec, "source_options", None) or {}).get("source")
                  or "").lower() == "fixture"
    return project_reader(
        spec, runtime_root, source="fixture" if fixture else source,
        ttl_s=ttl_s,
        token=None if fixture else (token if token is not None
                                    else (token_getter or (lambda *_a: None))()))


def project_writer(spec, **options):
    """The writer one project process uses, over the same provider."""
    return build_writer(str(getattr(spec, "source_provider", "") or "github"),
                        repo=str(getattr(spec, "repo", "") or ""), **options)


#: Cache directory name under a project's runtime root.
CACHE_DIR_NAME = "github_cache"

register("github", reader=_github_reader, writer=_github_writer)
register("fixture", reader=_fixture_reader)

__all__ = [
    "CACHE_DIR_NAME",
    "PATH_OPTIONS",
    "PROVIDERS",
    "READERS",
    "WRITERS",
    "build_reader",
    "build_writer",
    "path_options",
    "project_reader",
    "project_source",
    "project_writer",
    "providers",
    "register",
]

# Re-exported so a caller of the registry does not need two imports.
_ = (IssueListing, PageResult)
