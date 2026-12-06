"""A kimi-code config fixture, so a case does not depend on this machine.

Why this exists (#209 B): ``dispatch_cli.load_catalog`` and ``direct._model_windows``
read ``~/.kimi-code/config.toml``. On a developer box that file exists and names
real models, so a case that expects a 1 MiB window or a non-empty dropdown passes.
On a CI runner it does not exist, the catalog raises, the window is unknown, and
the same cases fail -- measured 2026-12-06 on run ``47607329377``, six cases across
four files. The code was right in both places; the *test* was reading the laptop.

:func:`pinned` writes a small TOML, points ``$KIMI_CODE_CONFIG_FILE`` at it for one
block, and restores the variable afterwards. The models are invented on purpose:
a case that asserted a real alias would go red when somebody edits their config.

Two block shapes are needed, and they are different facts:

* :func:`pinned` keeps the variable for the duration of a ``with`` block;
* :func:`set_up`/:func:`tear_down` do the same for a ``unittest`` case whose
  ``setUp`` is already long -- the caller keeps the old value and passes it back.

``os.environ`` is the carrier because that is what :mod:`super_agent.paths` reads;
patching the reader instead would leave the real path in play for any code that
calls it directly, which is how the first version of this fixture was fooled.
"""
from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path

#: The variable :mod:`super_agent.paths` honours above ``~/.kimi-code/config.toml``.
CONFIG_ENV = "KIMI_CODE_CONFIG_FILE"

#: A window wide enough that a percentage is meaningful and small enough to spot
#: in a failure message. ``test_ctx_wire``'s fixture model resolves to this.
WINDOW = 1048576

#: One provider, two models, one of them carrying the effort list a dropdown
#: needs. Deliberately unlike any real config: no alias here should ever be
#: asserted by name, or the case would encode somebody's deployment.
FIXTURE = f"""\
[providers.fixture]
type = "openai"
base_url = "http://127.0.0.1:1/v1"
api_key = ""

[models."fixture/wide"]
provider = "fixture"
model = "wide"
max_context_size = {WINDOW}

#: The alias ``test_ctx_wire`` writes into a wire record. It is not a real
#: deployment's name; the case cares that the window resolves, not which model.
[models."kimi-code/k3"]
provider = "fixture"
model = "k3"
max_context_size = {WINDOW}

[models."fixture/narrow"]
provider = "fixture"
model = "narrow"
max_context_size = 262144
support_efforts = [ "low", "high" ]
default_effort = "high"
"""


def write(directory) -> Path:
    """Write :data:`FIXTURE` under ``directory`` and return its path."""
    path = Path(directory) / "config.toml"
    path.write_text(FIXTURE, encoding="utf-8")
    return path


@contextlib.contextmanager
def pinned(path):
    """Point ``$KIMI_CODE_CONFIG_FILE`` at ``path`` for one block."""
    saved = os.environ.get(CONFIG_ENV)
    os.environ[CONFIG_ENV] = str(path)
    try:
        yield path
    finally:
        if saved is None:
            os.environ.pop(CONFIG_ENV, None)
        else:
            os.environ[CONFIG_ENV] = saved


def set_up(directory) -> str | None:
    """Pin a fresh fixture and return the variable's previous value."""
    return _swap(str(write(directory)))


def _swap(value: str) -> str | None:
    saved = os.environ.get(CONFIG_ENV)
    os.environ[CONFIG_ENV] = value
    return saved


def tear_down(saved: str | None) -> None:
    """Undo :func:`set_up`, including the "it was unset" case."""
    if saved is None:
        os.environ.pop(CONFIG_ENV, None)
    else:
        os.environ[CONFIG_ENV] = saved


def temporary() -> tuple[Path, tempfile.TemporaryDirectory]:
    """A fixture in its own temp dir, with the dir so the caller owns cleanup."""
    tmp = tempfile.TemporaryDirectory()
    return write(tmp.name), tmp
