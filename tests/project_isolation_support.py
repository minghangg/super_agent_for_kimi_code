"""Three projects on real directories, for the P3 isolation acceptance (P3-5).

Why a shared module
-------------------
P3-1 through P3-3 each carried their own two-project fixture, sized to the one
question that batch asked. The acceptance case is the whole set at once --
Rust, Python and Web side by side, each with its own cwd, rules, model and
source -- and restating that fixture in four files is how the four come to
describe slightly different projects.

What makes it a *real* fixture rather than string comparison
------------------------------------------------------------
Every directory is created on disk under the process temp root, and the paths
are built with :class:`pathlib.Path`, so Windows gets ``C:\\…\\rust`` and POSIX
gets ``/tmp/…/rust`` from the same code. The rule files are written, so
``charter_layers`` answers from files that exist -- the case where a path is
merely spelled right but nothing is there is exactly the failure the isolation
question is about.

The three projects are the task card's table:

    rust-project    cwd=<tmp>/work/rust  rules=A  model=R  source=github
    python-project  cwd=<tmp>/work/py    rules=B  model=P  source=github
    web-project     cwd=<tmp>/work/web   rules=C  model=W  source=fixture
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

#: The three fixed projects. ``rules`` is the marker written into every role
#: file, so a test can say "this layer came from B" by reading one line.
PROJECTS = {
    "rust-project": {"dir": "rust", "rules": "A", "model": "R", "source": "github"},
    "python-project": {"dir": "py", "rules": "B", "model": "P", "source": "github"},
    "web-project": {"dir": "web", "rules": "C", "model": "W", "source": "fixture"},
}

#: Roles every project writes a layer for.
ROLES = ("worker", "qa", "pm", "at")

#: A fourth project, used to prove that adding one is a Spec change only.
FOURTH = {"key": "go-project", "dir": "go", "rules": "D", "model": "G",
          "source": "github"}


class ThreeProjects:
    """One temp root holding the three projects, their rules and their models.

    Used as a context manager: ``with ThreeProjects() as fx:`` -- the temp root
    is removed on exit.
    """

    def __init__(self, projects: dict | None = None) -> None:
        self.projects = dict(projects or PROJECTS)
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.work = self.root / "work"
        self.session_root = self.root / "sessions"
        self.session_root.mkdir(parents=True)
        self.dirs: dict[str, Path] = {}
        self.rules: dict[str, Path] = {}
        for key, spec in self.projects.items():
            self._make(key, spec)

    # ------------------------------------------------------------------ build
    def _make(self, key: str, spec: dict) -> None:
        cwd = self.work / spec["dir"]
        rules = cwd / ".kimi" / "rules"
        rules.mkdir(parents=True)
        for role in ROLES:
            (rules / f"{role}.md").write_text(
                f"{spec['rules']} {role}.md for {key}\n", encoding="utf-8")
        self.dirs[key] = cwd
        self.rules[key] = rules

    # ------------------------------------------------------------------ shapes
    def entry(self, key: str) -> dict:
        """The allowlist entry for one project: exactly what a deployment writes."""
        spec = self.projects[key]
        entry = {"repo": f"owner/{key}", "cwd": str(self.dirs[key]),
                 "rules_root": str(self.rules[key]),
                 "model_profile": spec["model"], "at_mode": False}
        if spec["source"] != "github":
            entry["source"] = {"provider": spec["source"],
                               "options": {"dir": f"{spec['dir']}-fixtures"}}
        return entry

    def allowlist(self, *, extra: dict | None = None) -> dict:
        projects = {key: self.entry(key) for key in self.projects}
        projects.update(extra or {})
        return {"schema_version": 1,
                "defaults": {"mode": "observe", "creation_mode": "pm_created"},
                "projects": projects}

    def model_table(self) -> dict:
        """Every project declares its own model for every role."""
        return {"profiles": {role: {"model": "global", "effort": "high"}
                             for role in ("worker", "qa", "pm")},
                "projects": {key: {"profiles": {role: {"model": spec["model"],
                                                       "effort": "high"}
                                                for role in ("worker", "qa", "pm")}}
                             for key, spec in self.projects.items()}}

    # ------------------------------------------------------------------ reading
    def layer_marker(self, layers) -> str:
        """The first word of the project layer: ``A``/``B``/``C``, or ``""``."""
        path = layers[3] if layers and len(layers) > 3 else ""
        if not path or not Path(path).is_file():
            return ""
        return Path(path).read_text(encoding="utf-8").split()[0]

    def close(self) -> None:
        self._tmp.cleanup()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


def write_credentials(root: Path, tokens: dict) -> Path:
    """``<root>/auth/projects/<key>.env`` for each key; returns the auth root.

    Written through the shape :mod:`super_agent.github.credential` reads, so a
    test proves the real reader answers, not a stub of it.
    """
    auth = Path(root) / "auth" / "projects"
    auth.mkdir(parents=True, exist_ok=True)
    for key, token in tokens.items():
        (auth / f"{key}.env").write_text(f"GITHUB_TOKEN={token}\n", encoding="utf-8")
    return auth.parent


def credential_env(auth_root: Path) -> dict:
    """The mapping a test patches ``agent_config.get`` with for project tokens.

    ``github.project_credentials_dir`` has no environment variable (it is a
    deployment key, not a machine one), so a test points the reader at its own
    directory by patching that key -- which is also the only way a real
    deployment would set it.
    """
    return {"github.project_credentials_dir":
            str(Path(auth_root) / "projects")}


def write_table(path: Path, table: dict) -> Path:
    """Write a JSON table beside a test, returning the path."""
    path.write_text(json.dumps(table), encoding="utf-8")
    return path
