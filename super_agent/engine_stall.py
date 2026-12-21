"""The all-thread stack a stalled engine leaves behind, and its stack files.

Split out of :mod:`super_agent.engine_loop_log` (#208 尺寸收口). The trail and
the stack share a reader but not a mechanism: the trail is JSON rows with a byte
bound, this module is :mod:`faulthandler` plus one ``engine_stall_<time>_*.txt``
per capture. Keeping both in one file put that module over the 300 logic-line
target for no reason a reader could act on.

The properties a reader relies on, unchanged by the move:

* **every thread, named.** :func:`capture_stacks` dumps every thread of this
  process (file, line, function -- no locals, no configuration bodies) and puts
  ``name=<thread name>`` on each header, so the engine thread is tellable from a
  component thread.
* **no credential value.** ``faulthandler`` never prints a local, so the
  ``name=value`` scrub normally matches nothing; it is here because the
  guarantee must not depend on that implementation detail.
* **bounded stack files.** :func:`write_stack` keeps only the newest ``keep``
  ``engine_stall_*.txt`` files in the directory it writes to.
"""
from __future__ import annotations

import datetime as dt
import faulthandler
import re
import tempfile
import threading
from pathlib import Path

#: Stack files are named ``engine_stall_<utc stamp>_<random>.txt``; the reader
#: globs the same pattern, so the two spellings live here together.
STACK_PREFIX = "engine_stall_"
STACK_SUFFIX = ".txt"
STACK_GLOB = f"{STACK_PREFIX}*{STACK_SUFFIX}"

#: ``Thread 0x000044dc (most recent call first):`` and the current-thread form.
_THREAD_HEAD = re.compile(r"^(Current thread|Thread) (0x[0-9a-fA-F]+)(.*)$")

#: Belt and braces for the stack text. ``faulthandler`` prints file, line and
#: function -- never a local value -- so this normally matches nothing; it is
#: here because the guarantee must not depend on that implementation detail.
_CREDENTIAL_ASSIGN = re.compile(
    r"(?i)\b(token|secret|password|passwd|credential|authorization)\b"
    r"\s*[:=]\s*\S+")


def _dump_all_threads() -> str:
    """``faulthandler``'s all-thread dump, as text.

    ``dump_traceback`` needs a real file descriptor (``StringIO`` raises
    ``UnsupportedOperation``), so the dump goes through a temporary file. A dump
    that cannot be taken is returned as text, not raised: it must still leave a
    row that says so.
    """
    try:
        with tempfile.TemporaryFile("w+", encoding="utf-8") as fh:
            faulthandler.dump_traceback(file=fh, all_threads=True)
            fh.seek(0)
            return fh.read()
    except (OSError, RuntimeError, ValueError) as exc:
        return f"<faulthandler unavailable: {type(exc).__name__}: {exc}>"


def _annotate(text: str, labels: dict | None) -> str:
    """Put ``name=<thread name>`` on every thread header.

    ``faulthandler`` prints an id, not a name, so the reader cannot tell the
    engine thread from a component thread. ``labels`` wins over the registry.
    """
    names: dict[int, str] = {}
    for thread in threading.enumerate():
        if thread.ident is not None:
            names[thread.ident] = thread.name
    for ident, label in (labels or {}).items():
        try:
            names[int(ident)] = str(label)
        except (TypeError, ValueError):
            continue
    out = []
    for line in text.splitlines():
        match = _THREAD_HEAD.match(line)
        if match:
            name = names.get(int(match.group(2), 16))
            if name and " name=" not in match.group(3):
                line = (f"{match.group(1)} {match.group(2)} name={name}"
                        f"{match.group(3)}")
        out.append(line)
    return "\n".join(out)


def scrub(text) -> str:
    """Remove credential-shaped assignments from diagnostic text."""
    return _CREDENTIAL_ASSIGN.sub(r"\1=<redacted>", str(text))


def capture_stacks(*, labels: dict | None = None) -> str:
    """Every thread of this process, with names, as one text block.

    ``labels`` maps ``threading.get_ident()`` to the caller's name; threads it
    does not name keep the registry name.
    """
    return scrub(_annotate(_dump_all_threads(), labels))


def write_stack(path, stack: str, keep: int = 1) -> Path:
    """Write one stack and keep only the newest ``keep`` stack files.

    ``path`` is the trail file the stack belongs beside; only its directory is
    used. The newest file sorts last and is never removed, so a failed sort or
    an mtime tie cannot delete the stack that was just written.
    """
    if isinstance(keep, bool) or not isinstance(keep, int) or keep < 1:
        raise ValueError(f"keep 必须是正整数，收到 {keep!r}")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # The stamp carries microseconds so two writes inside the same second still
    # order by name; ``NamedTemporaryFile``'s random tail is the tie-break of
    # last resort and must not decide which stack survives.
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", newline="\n", dir=path.parent,
            prefix=f"{STACK_PREFIX}{stamp}_", suffix=STACK_SUFFIX,
            delete=False) as fh:
        fh.write(stack + "\n")
        written = Path(fh.name)
    # Retention must delete the oldest, and the file just written is never the
    # victim. Sorting by ``(p == written, mtime, name)`` relied on mtime alone
    # for the rest: two writes in the same millisecond (routine on Linux) then
    # left the name's random tail deciding which stack survived — the test for
    # this rule failed exactly that way. The explicit "written is newest" step
    # makes the answer independent of clock resolution.
    # Order by the stamp in the name first: two writes inside one millisecond
    # share ``st_mtime_ns``, and the name is the only thing that still knows
    # which came first (its prefix is a microsecond stamp, its tail random).
    ordered = sorted(path.parent.glob(STACK_GLOB),
                     key=lambda p: (p.name.split("_", 1)[0],
                                    p.stat().st_mtime_ns, p.name))
    if written in ordered:
        ordered.remove(written)
        ordered.append(written)
    for old in ordered[:-keep]:
        old.unlink()
    return written
