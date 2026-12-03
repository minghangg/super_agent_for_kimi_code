"""Dead rule references inside a charter: the two shapes, found one way (#179).

Why this module exists
----------------------
ISS-107 and the private-path defect share a reader and therefore share a check:
a charter that names ``rules/shared/rules/fail_loud.md`` and a charter that names
``lwa/rules/worker_conduct.md`` both send a fresh session to a file that is not
there. Two checks would let a caller ask one and believe the answer.

Split out of :mod:`super_agent.charters` by #179, which needed the layer list to
answer for a **document** rather than for this process. That change pushed
``charters.py`` past the 300-logic-line target, and this block is the natural one
to move: it reads text and a root, it never reads the configuration, and its
callers (``broken_charters``, ``describe``) are three call sites on one subject.

Nothing here writes, and nothing here decides which layers a session reads.
"""
from __future__ import annotations

import re
from pathlib import Path

#: A private-workbench prefix. A path starting with this can never resolve in a
#: public clone, so it is a dead pointer by construction, not by absence.
PRIVATE_PREFIX = "lwa/"

#: Rule references in code spans, Markdown links, or plain prose. Both forms are
#: collected: a package-relative ``rules/...`` and a private ``lwa/rules/...``.
#: Absolute paths are excluded by the left boundary -- those are a private-path
#: defect for the privacy gate, not a missing-reference claim.
REF_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])((?:lwa/)?rules/[A-Za-z0-9_./-]+\.md)"
    r"(?![A-Za-z0-9_./-])"
)


def unresolved_refs(text: str, root: Path | None = None) -> list[str]:
    """Every rule reference a charter makes that this package cannot answer.

    Two defects, deliberately one function, because a reader who follows a
    pointer cannot tell them apart -- both are "the file you were told to read
    is not here":

    * **``rules/...``** -- a package-relative path whose target is absent.
      This is ISS-107: the charter shipped, the rule it named did not.
    * **``lwa/...``** -- a pointer into the private workbench. A fresh clone has
      no such directory, so the reference can never resolve. This is the shape
      that hid behind prose in ``worker.md``: it read as an ordinary path and
      no check looked at it.
    """
    base = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    missing = []
    for ref in REF_RE.findall(text):
        if ref.startswith(PRIVATE_PREFIX):
            if ref not in missing:
                missing.append(ref)
        elif not (base / ref).is_file() and ref not in missing:
            missing.append(ref)
    return missing


__all__ = ["PRIVATE_PREFIX", "REF_RE", "unresolved_refs"]
