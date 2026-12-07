"""What a platform layer answers for a name it deliberately does not have.

#211 split one ``procs`` module into two trees, so the probes that used to sit
side by side now live on one side each: ``kill_alive`` / ``/proc`` on POSIX,
``OpenProcess`` / ``tasklist`` / ``wmic`` / CIM on Windows. A caller that reaches
for the other side's name gets the plain ``AttributeError`` Python would raise
anyway - which reads as "this module is broken" rather than "you asked the wrong
platform".

Raising a named error turns that into one sentence the reader can act on. It is
still an ``AttributeError`` subclass, so ``hasattr`` keeps working and the
import-time contract (a name the tree does not carry is simply absent) does not
change; only the message gets a useful answer.

Deliberately not a compatibility shim: it does not *supply* the other side's
probe. A POSIX process cannot run ``tasklist``, and an ``os.kill`` on Windows
terminates the target - an alias would hide exactly the mistake worth catching.
"""
from __future__ import annotations

#: Names owned by the *other* tree. Reaching for one of these is a mistake in
#: the caller, not a gap in this module.
FOREIGN_PROBES = frozenset({
    "cim_cmdline",
    "kill_alive",
    "openprocess_alive",
    "proc_cmdline",
    "tasklist_alive",
    "wmic_cmdline",
})


def foreign_probe_error(tree: str, name: str) -> AttributeError | None:
    """The error for a probe this tree does not own, or ``None`` when unknown.

    ``tree`` names the tree being asked, so the message says which side the
    name belongs to instead of leaving the reader to diff two directories.
    """
    if name not in FOREIGN_PROBES:
        return None
    owner = "windows" if tree == "linux" else "linux"
    return AttributeError(
        f"{name!r} is not part of the {tree} platform tree: it belongs to "
        f"{owner}. Ask super_agent.platform_parts.procs for the selected "
        f"platform's probe, or import the {owner} tree directly when the "
        f"question is platform-specific.")


__all__ = ["FOREIGN_PROBES", "foreign_probe_error"]
