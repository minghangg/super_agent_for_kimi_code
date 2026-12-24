"""Runtime source-identity reader for deployment selection."""
from __future__ import annotations

import json
from pathlib import Path


def source_identity(runtime) -> dict:
    """The ``source_identity.json`` a runtime root carries, or ``{}``.

    Read, never synthesised: a source without an id mapping has no file, and
    inventing an empty one would tell a restore "there were no external ids".
    """
    path = Path(runtime) / "source_identity.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"problem": "unreadable"}
    return data if isinstance(data, dict) else {"problem": "not_an_object"}

__all__ = ["source_identity"]
