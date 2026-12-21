"""One project, one resolved spec: the single place a project is interpreted (P3-1).

Why this module exists
----------------------
A project's identity was assembled in several places from the same allowlist
dictionary: ``pm_dispatch_probe.worker_cwd`` for the directory,
``charters.project_root`` for the rules, ``model_profile_table`` for the model,
and each caller picked its own default when a key was absent. Those answers
could disagree, and the disagreements were silent -- a QA that read another
project's rules looked exactly like a QA with no rules.

Now there is one function: :func:`spec_from_entry` reads an allowlist project
entry and answers every question at once. A caller that needs "which rules does
this project read" asks the spec, not the dictionary.

Three rules the shape encodes
-----------------------------
* **``repo`` is a thread namespace**, never a path. Only ``github`` is
  implemented today; a future provider must add a name here, not reinterpret
  ``repo`` as a directory.
* **``rules_root`` is explicit or derived from ``cwd``**, never from the
  process working directory. A relative value is anchored by a named anchor
  (:data:`ANCHORS`), so the same config means the same directory from any cwd.
* **two projects may not share rules by accident.** Same ``cwd`` with no
  distinct declared ``rules_root`` is refused, and so is one legacy
  ``charter.project_root`` covering several projects. Sharing was the previous
  behaviour and it is the defect: the second project silently read the first
  project's rules.

``ProjectSpec`` is frozen and serialisable: :meth:`ProjectSpec.to_manifest`
emits only public fields, and the credential is a **pointer** -- a name or a
path, never key material (``credential_ref`` refuses key material on write).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from . import credential_ref

#: The only source provider this batch implements. Named here so a future one
#: is added in one place, and so ``repo`` cannot be redefined as a file path.
DEFAULT_PROVIDER = "github"

#: Where a project keeps its own rules when it declares nothing else.
RULES_DIR = Path(".kimi") / "rules"

#: The two directories a **relative** ``rules_root`` may be anchored to. There
#: is no third option on purpose: "relative to wherever this process started"
#: is the drift this rule exists to remove.
ANCHORS = ("cwd", "workbench")


class ProjectSpecError(ValueError):
    """A project entry that cannot become a spec, or a table that cannot be one set."""


@dataclass(frozen=True)
class ProjectSpec:
    """Everything one project is, resolved once.

    Frozen because it is handed to sessions: a caller that could edit it would
    be a second place the project is defined. ``source_options`` is a plain dict
    because it is the plugin namespace and its keys are the plugin's, not ours.
    """

    key: str
    repo: str
    cwd: Path
    rules_root: Path | None
    source_provider: str = DEFAULT_PROVIDER
    source_options: dict = field(default_factory=dict)
    credential_ref: str = ""
    model_profile: str = ""
    at_mode: bool = False
    #: Which AgentRuntime runs this project's sessions (P6-3). Defaulted so a
    #: spec written before the field existed keeps working; an unknown name is
    #: refused by ``runtimes.build_runtime``, never silently swapped.
    agent_runtime: str = "kimi_code"
    #: ``observe`` or ``assist``: what this project's own process may do. The
    #: default is the fail-closed one; a project that does not declare its mode
    #: is a watcher, never an actor.
    mode: str = "observe"
    #: The write gate this project runs under (allowlist parity): an issue must
    #: be listed to be actionable. Empty means the deployment declared none and
    #: the child's one-entry allowlist omits the key (free listing, no writes
    #: until an issue is registered).
    issues: tuple = ()
    actions: tuple = ()
    roles: tuple = ()

    def to_manifest(self) -> dict:
        """The public fields a migration manifest carries.

        Paths as strings (a manifest is JSON), ``rules_root`` as ``None`` when
        the project has no layer, and ``credential_ref`` as the pointer only --
        the same boundary :mod:`super_agent.credential_ref` enforces on write.
        """
        return {
            "key": self.key,
            "repo": self.repo,
            "cwd": str(self.cwd),
            "rules_root": str(self.rules_root) if self.rules_root else None,
            "source_provider": self.source_provider,
            "source_options": dict(self.source_options),
            "credential_ref": self.credential_ref,
            "model_profile": self.model_profile,
            "at_mode": self.at_mode,
            "agent_runtime": self.agent_runtime,
            "mode": self.mode,
            "issues": sorted(int(i) for i in self.issues),
            "actions": sorted(str(a) for a in self.actions),
            "roles": sorted(str(r) for r in self.roles),
        }


def _text(value, label: str, *, required: bool = True) -> str:
    """A stripped non-empty string, or the refusal naming ``label``."""
    text = str(value).strip() if isinstance(value, (str, int, float)) else ""
    if text:
        return text
    if required:
        raise ProjectSpecError(f"{label} 必须是非空字符串，实际 {value!r}")
    return ""


def _cwd(key: str, raw) -> Path:
    """The project directory: absolute, because nothing may anchor it implicitly.

    The same rule ``pm_dispatch_probe.absolute_cwd`` applies to the dispatch
    path -- a relative cwd would move with the process and take the rules with
    it -- stated here so the spec cannot be built from a value that reader would
    refuse.
    """
    text = _text(raw, f"项目 {key!r} 的 cwd")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise ProjectSpecError(
            f"项目 {key!r} 的 cwd 不是绝对路径：{text!r}（cwd 决定会话在哪里跑，"
            f"不能随进程 cwd 漂移；请写绝对路径）")
    return path.resolve()


def _rules_pair(key: str, raw) -> tuple[str, str]:
    """``(path_text, anchor)`` from a string or an explicit object form."""
    if isinstance(raw, dict):
        unknown = sorted(set(raw) - {"path", "anchor"})
        if unknown:
            raise ProjectSpecError(
                f"项目 {key!r} 的 rules_root 有不认识的字段 {unknown}；只接受 path/anchor")
        text = _text(raw.get("path"), f"项目 {key!r} 的 rules_root.path")
        anchor = _text(raw.get("anchor", "cwd"), f"项目 {key!r} 的 rules_root.anchor")
    else:
        text = _text(raw, f"项目 {key!r} 的 rules_root")
        anchor = "cwd"
    if anchor not in ANCHORS:
        raise ProjectSpecError(
            f"项目 {key!r} 的 rules_root.anchor 只能是 {ANCHORS}，实际 {anchor!r}")
    return text, anchor


def _rules_root(key: str, raw, cwd: Path, workbench: Path | None) -> Path | None:
    """The project layer, or ``None`` when the project has none.

    Absent declaration means ``<cwd>/.kimi/rules``, and a directory that is not
    there answers ``None`` -- "this project has no own rules" is ordinary, not
    an error (``charters`` treats a missing project layer the same way). A
    **declared** root is returned even if the directory does not exist yet: the
    deployment said where it belongs, and creating it later is not a config
    change.
    """
    if raw in (None, ""):
        derived = (cwd / RULES_DIR).resolve()
        return derived if derived.is_dir() else None
    text, anchor = _rules_pair(key, raw)
    path = Path(text).expanduser()
    if path.is_absolute():
        return path.resolve()
    if anchor == "workbench":
        if workbench is None:
            raise ProjectSpecError(
                f"项目 {key!r} 的 rules_root 用 workbench 锚点，但没有给工作台根")
        return (Path(workbench).expanduser() / path).resolve()
    return (cwd / path).resolve()


def _source(key: str, raw) -> tuple[str, dict]:
    """``(provider, options)``; ``github`` with no options when undeclared."""
    if raw in (None, ""):
        return DEFAULT_PROVIDER, {}
    if isinstance(raw, str):
        return _text(raw, f"项目 {key!r} 的 source"), {}
    if not isinstance(raw, dict):
        raise ProjectSpecError(f"项目 {key!r} 的 source 应是对象或 provider 名")
    unknown = sorted(set(raw) - {"provider", "options"})
    if unknown:
        raise ProjectSpecError(
            f"项目 {key!r} 的 source 有不认识的字段 {unknown}；只接受 provider/options")
    provider = _text(raw.get("provider", DEFAULT_PROVIDER),
                     f"项目 {key!r} 的 source.provider")
    options = raw.get("options") or {}
    if not isinstance(options, dict):
        raise ProjectSpecError(f"项目 {key!r} 的 source.options 应是对象")
    return provider, dict(options)


def _credential_ref(key: str, entry: dict) -> str:
    """The pointer this project's credential is named by; ``""`` = inherit.

    A declared ``credential`` is the name to use. Otherwise the existing
    ``credentials.git`` reference is rendered as one string, because the spec
    carries one field: ``helper=<name>`` / ``ssh_key_path=<path>``, both
    pointers. Key material never appears -- :func:`credential_ref.problem`
    refuses it before this runs.
    """
    named = entry.get("credential")
    if named not in (None, ""):
        return _text(named, f"项目 {key!r} 的 credential")
    git = credential_ref.git_reference((entry.get("credentials") or {}).get("git")
                                       if isinstance(entry.get("credentials"), dict) else None)
    return ";".join(f"{name}={value}" for name, value in git.items())


def _mode(key: str, raw) -> str:
    """The entry's declared mode; undeclared is ``observe``, never a guess."""
    if raw in (None, ""):
        return "observe"
    text = _text(raw, f"项目 {key!r} 的 mode")
    if text not in ("observe", "assist"):
        raise ProjectSpecError(
            f"项目 {key!r} 的 mode 只能是 observe/assist，实际 {text!r}")
    return text


def _int_list(key: str, raw, label: str) -> tuple:
    """A list of positive ints (the issue gate); absent or empty is ``()``."""
    if raw in (None, ""):
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ProjectSpecError(f"项目 {key!r} 的 {label} 必须是整数列表，实际 {raw!r}")
    out = []
    for item in raw:
        try:
            number = int(item)
        except (TypeError, ValueError):
            raise ProjectSpecError(
                f"项目 {key!r} 的 {label} 只收正整数，实际 {item!r}") from None
        if number <= 0:
            raise ProjectSpecError(
                f"项目 {key!r} 的 {label} 只收正整数，实际 {item!r}")
        out.append(number)
    return tuple(sorted(set(out)))


def _str_list(key: str, raw, label: str) -> tuple:
    """A list of non-empty strings (actions/roles); absent is ``()``."""
    if raw in (None, ""):
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ProjectSpecError(f"项目 {key!r} 的 {label} 必须是字符串列表，实际 {raw!r}")
    out = []
    for item in raw:
        text = _text(item, f"项目 {key!r} 的 {label}")
        out.append(text)
    return tuple(sorted(set(out)))


def spec_from_entry(key: str, entry, *, workbench_root=None) -> ProjectSpec:
    """One allowlist project entry as a :class:`ProjectSpec`.

    ``workbench_root`` is the deployment root a relative ``rules_root`` may be
    anchored to; omitted means "no workbench anchor available", which is only an
    error when an entry actually asks for one.
    """
    key = _text(key, "project key")
    if not isinstance(entry, dict):
        raise ProjectSpecError(f"项目 {key!r} 必须是对象")
    repo = _text(entry.get("repo"), f"项目 {key!r} 的 repo")
    if repo.count("/") != 1:
        raise ProjectSpecError(f"项目 {key!r} 的 repo 必须是 'owner/name'，实际 {repo!r}")
    cwd = _cwd(key, entry.get("cwd"))
    provider, options = _source(key, entry.get("source"))
    model = _text(entry.get("model_profile"), f"项目 {key!r} 的 model_profile",
                  required=False)
    runtime = _text(entry.get("agent_runtime"), f"项目 {key!r} 的 agent_runtime",
                    required=False)
    return ProjectSpec(
        key=key,
        repo=repo,
        cwd=cwd,
        rules_root=_rules_root(key, entry.get("rules_root"), cwd,
                               Path(workbench_root) if workbench_root else None),
        source_provider=provider,
        source_options=options,
        credential_ref=_credential_ref(key, entry),
        model_profile=model,
        at_mode=bool(entry.get("at_mode", False)),
        agent_runtime=runtime or "kimi_code",
        mode=_mode(key, entry.get("mode")),
        issues=_int_list(key, entry.get("issues"), "issues"),
        actions=_str_list(key, entry.get("actions"), "actions"),
        roles=_str_list(key, entry.get("roles"), "roles"),
    )


def _explicit_rules(entry) -> bool:
    return isinstance(entry, dict) and entry.get("rules_root") not in (None, "")


def check_shared_rules(specs: dict) -> None:
    """Refuse two projects that would read the same rules from one ``cwd``.

    The default ``<cwd>/.kimi/rules`` is the same directory for every project
    that runs in one checkout, so two projects there must each declare their
    own ``rules_root`` -- and the resolved roots must differ. This is the case
    the old behaviour hid: the second project read the first one's rules and
    nothing said so.
    """
    by_cwd: dict = {}
    for spec in specs.values():
        by_cwd.setdefault(spec.cwd, []).append(spec)
    for cwd, group in by_cwd.items():
        if len(group) < 2:
            continue
        keys = ", ".join(sorted(s.key for s in group))
        roots = {s.rules_root for s in group}
        if len(roots) < len(group):
            raise ProjectSpecError(
                f"项目 {keys} 共用 cwd {cwd}，但没有各自不同的 rules_root："
                f"默认的 {RULES_DIR} 会被它们共享。请为每个项目声明自己的 rules_root")


def check_legacy_project_root(specs: dict, legacy: str) -> None:
    """Retire one ``charter.project_root`` covering several projects.

    ``charter.project_root`` was a single directory for the whole deployment.
    With one project that is still the same fact and is applied; with more it
    is exactly the silent sharing this batch removes, so it is refused and the
    migration is named.
    """
    if not str(legacy or "").strip() or not specs:
        return
    if len(specs) > 1:
        keys = ", ".join(sorted(specs))
        raise ProjectSpecError(
            f"charter.project_root 只有一个目录，但配置了 {len(specs)} 个项目（{keys}）："
            f"同一个规则目录不能赋给所有项目。请把 charter.project_root 迁移为每个项目"
            f"自己的 rules_root")


def specs_from_allowlist(data, *, workbench_root=None, legacy_project_root="") -> dict:
    """Every project in one allowlist document, resolved and cross-checked.

    The checks run on the **set**, not one entry at a time: shared ``cwd`` and a
    legacy shared root are facts about the table, and a per-entry validator
    cannot see them.
    """
    if not isinstance(data, dict):
        raise ProjectSpecError("allowlist 根必须是对象")
    projects = data.get("projects")
    if not isinstance(projects, dict):
        raise ProjectSpecError("allowlist.projects 必须是对象")
    specs = {key: spec_from_entry(key, entry, workbench_root=workbench_root)
             for key, entry in projects.items()}
    check_legacy_project_root(specs, legacy_project_root)
    if len(specs) == 1 and str(legacy_project_root or "").strip():
        only = next(iter(specs.values()))
        if only.rules_root is None:
            specs[only.key] = replace(
                only, rules_root=Path(legacy_project_root).expanduser().resolve())
    check_shared_rules(specs)
    return specs


__all__ = [
    "ANCHORS",
    "DEFAULT_PROVIDER",
    "RULES_DIR",
    "ProjectSpec",
    "ProjectSpecError",
    "check_legacy_project_root",
    "check_shared_rules",
    "spec_from_entry",
    "specs_from_allowlist",
]
