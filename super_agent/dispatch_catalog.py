"""Which provider / model / effort a dispatch runs on, and how it is validated.

Why this module exists (#166)
-----------------------------
:mod:`super_agent.dispatch_cli` is the dispatcher: it resolves a port, creates a
session, submits a prompt, waits for the turn. Reading ``config.toml`` and
answering "is this triple legal" is a different subject -- it takes a path and
three strings and returns a triple or a refusal, touching no session state. It
was charged to the dispatcher because that is its only caller, which is the
argument that keeps a 1500-line module growing.

What moves here: the TOML read, :class:`Catalog`, the resolver, and the three
refusal messages that print the available choices. What stays in the dispatcher:
:class:`DispatchError` itself. The exception is the dispatcher's contract with
its caller -- its exit code, its catch site -- and a shared module that raised
its own type would give one failure two identities.

The validation rule is unchanged and worth restating, because it is the reason
the resolver exists at all (user ruling 2026-10-15): a ``--model`` that does not
exist, or that belongs to another provider, **fails loudly and prints the
choices**. A wrong pair must never run silently on whichever provider the alias
happens to map to.
"""
from __future__ import annotations

import os

#: Environment variable naming an alternative kimi-code config file.
CONFIG_ENV = "KIMI_CODE_CONFIG_FILE"


class CatalogError(RuntimeError):
    """The model catalog cannot be read. The dispatcher re-raises as its own."""


class Catalog:
    """Providers and their models, as declared in the kimi-code config file."""

    def __init__(self, providers: dict[str, list[str]], models: dict[str, dict]) -> None:
        self.providers = providers  # provider name -> [model alias, ...]
        self.models = models  # alias -> {provider, support_efforts, default_effort}

    @property
    def aliases(self) -> list[str]:
        return sorted(self.models)

    def provider_of(self, alias: str) -> str:
        return self.models.get(alias, {}).get("provider", "")

    def efforts_of(self, alias: str) -> list[str]:
        return self.models.get(alias, {}).get("support_efforts", [])

    def default_effort_of(self, alias: str) -> str:
        return self.models.get(alias, {}).get("default_effort", "")

    def render(self) -> str:
        lines: list[str] = []
        for name in sorted(self.providers):
            lines.append(f"  {name}")
            for alias in self.providers[name]:
                efforts = self.efforts_of(alias)
                if efforts:
                    shown = " / ".join(efforts)
                    default = self.default_effort_of(alias)
                    if default:
                        shown += f"   (default: {default})"
                    lines.append(f"    --model {alias}    --effort {shown}")
                else:
                    lines.append(
                        f"    --model {alias}    (no support_efforts declared: "
                        "no thinking effort can be requested)"
                    )
            lines.append("")
        if lines:
            lines.pop()
        return "\n".join(lines)


def toml_load(path: str) -> dict:
    """Parse one TOML file with whatever reader this interpreter has."""
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        import tomllib  # Python >= 3.11
    except ModuleNotFoundError:  # pragma: no cover - 3.10 fallback
        try:
            import tomli as parser  # type: ignore[no-redef]
        except ModuleNotFoundError:
            try:
                import toml as parser  # type: ignore[no-redef]
            except ModuleNotFoundError as exc:
                raise CatalogError(
                    f"cannot parse {path}: no TOML reader available. Use Python >= 3.11, "
                    f"`pip install tomli`, or point {CONFIG_ENV} at a JSON export."
                ) from exc
        try:
            return parser.loads(raw.decode("utf-8-sig"))  # type: ignore[no-any-return]
        except Exception as exc:  # noqa: BLE001
            raise CatalogError(f"cannot parse {path}: {exc}") from exc
    return tomllib.loads(raw.decode("utf-8-sig"))


def load(path: str) -> Catalog:
    """Read the model tables out of ``path``; raise when it cannot be read."""
    if not os.path.isfile(path):
        raise CatalogError(
            f"config file not found: {path}. Set {CONFIG_ENV} to point at another one.")
    doc = toml_load(path)
    raw_providers = doc.get("providers") or {}
    raw_models = doc.get("models") or {}
    models: dict[str, dict] = {}
    for alias, entry in raw_models.items():
        if not isinstance(entry, dict):
            continue
        models[alias] = {
            "provider": str(entry.get("provider") or alias.split("/")[0]),
            "support_efforts": [str(e) for e in (entry.get("support_efforts") or [])],
            "default_effort": str(entry.get("default_effort") or ""),
        }
    providers: dict[str, list[str]] = {name: [] for name in raw_providers}
    for alias in sorted(models):
        entry = models[alias]
        provider = entry["provider"]
        # Prefix-only aliases (e.g. `codebuddy/deepseek-v4.1-flash`, whose
        # provider is `cdy2Api`) are filed under their declared provider, which
        # is also the only provider field the server actually persists.
        providers.setdefault(provider, []).append(alias)
    return Catalog(providers, models)


def choices(catalog: Catalog) -> str:
    return (
        f"providers ({len(catalog.providers)}):\n  "
        + "\n  ".join(sorted(catalog.providers))
        + f"\n\nprovider -> models ({len(catalog.models)}):\n"
        + catalog.render()
    )


def provider_problem(catalog: Catalog, provider: str) -> str:
    """The refusal text for an unknown provider, with a case hint when obvious."""
    known = sorted(catalog.providers)
    near = [p for p in known if p.lower() == provider.lower()]
    hint = f" Did you mean `{near[0]}` (case matters)?" if near else ""
    return f"unknown --provider `{provider}`.{hint}\n\n{choices(catalog)}"


def model_problem(catalog: Catalog, provider: str, model: str) -> str:
    """The refusal text for an unknown model, with a suffix hint when obvious."""
    tail = f"/{model}"
    near = [a for a in catalog.aliases if a.lower() == model.lower()]
    near += [a for a in catalog.aliases if a.lower().endswith(tail.lower()) and a not in near]
    hint = f" Did you mean `{near[0]}`?" if near else ""
    return (
        f"unknown --model `{model}` for provider `{provider}`.{hint}\n\n"
        f"models declared for `{provider}`:\n  "
        + "\n  ".join(catalog.providers.get(provider) or ["(none declared)"])
        + f"\n\nall choices:\n{choices(catalog)}"
    )


def effort_problem(catalog: Catalog, model: str, effort: str) -> str:
    """The refusal text for an unsupported effort, naming the ones that work."""
    efforts = catalog.efforts_of(model)
    if not efforts:
        detail = (
            f"model `{model}` declares no support_efforts in the config, so no thinking "
            "effort can be requested for it. Pick a model that declares some."
        )
    else:
        default = catalog.default_effort_of(model)
        detail = (
            f"`{effort}` is not in `{model}`'s support_efforts.\n  --effort "
            + " / ".join(efforts)
            + (f"   (default: {default})" if default else "")
        )
    return f"unsupported --effort.\n  {detail}"


def resolve(provider: str, model: str, effort: str, catalog: Catalog) -> tuple[str, str, str]:
    """``(provider, model, effort)`` after validation; raises ``CatalogError``.

    The error values are formatted strings, not exceptions, because the caller
    owns the exception type: it catches :class:`CatalogError` and re-raises its
    own ``DispatchError`` so that one failure keeps one identity.
    """
    if not provider:
        provider = "codebuddy"
    if not model:
        model = "cb-deepseek-v4.1-flash"
    if provider not in catalog.providers:
        raise CatalogError(provider_problem(catalog, provider))
    if model not in catalog.models:
        raise CatalogError(model_problem(catalog, provider, model))
    if catalog.provider_of(model) != provider:
        raise CatalogError(
            f"--model `{model}` belongs to provider `{catalog.provider_of(model)}`, "
            f"not `{provider}`.\n\nmodels declared for `{provider}`:\n  "
            + "\n  ".join(catalog.providers.get(provider) or ["(none declared)"])
        )
    if not effort:
        effort = catalog.default_effort_of(model)
    if effort not in catalog.efforts_of(model):
        raise CatalogError(effort_problem(catalog, model, effort))
    return provider, model, effort
