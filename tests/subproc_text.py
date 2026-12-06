"""Child-process output as the bytes it is: UTF-8, never the runner's codepage.

Why this exists (#209 r3, class 1): ``subprocess.run(..., text=True)`` decodes
with ``locale.getpreferredencoding()``. On a GitHub Windows runner that is
``cp1252``, so a child that prints Chinese gives the parent either a
``UnicodeDecodeError`` (swallowed into ``stdout=None``) or mojibake
(``'\xe6\u0153\xaa…'``). Both surfaced as ``AttributeError: 'NoneType' object
has no attribute 'strip'`` in unrelated-looking tests -- 12 of the 45 CI
failures were exactly this.

``text=True`` is therefore not enough: it picks the locale. The whole package
writes UTF-8 (``super_agent/__init__`` reconfigures its streams, every file it
writes is UTF-8), so the child's output is UTF-8 on every platform and the
parent must say so instead of guessing.

Two ways in, because the call sites differ in shape:

* :data:`TEXT` -- ``**TEXT`` spreads into ``subprocess.run``; this is the
  default and the one to reach for.
* :func:`completed` -- the whole call, for a site that wants the default
  ``capture_output`` too.

``errors="replace"`` keeps a child that genuinely writes invalid bytes from
turning into a crash: the text stays readable and the assertion fails on
content, which is the fact the case is about.
"""
from __future__ import annotations

import subprocess

#: Decode child output as UTF-8 whatever the console codepage is.
TEXT = {"text": True, "encoding": "utf-8", "errors": "replace"}


def completed(argv, **kwargs):
    """``subprocess.run`` with UTF-8 decoding and captured output by default."""
    kwargs.setdefault("capture_output", True)
    kwargs.update(TEXT)
    # ``check=False`` is explicit on purpose: the caller reads the exit code as
    # its measurement, and PLW1510 wants that stated rather than defaulted.
    return subprocess.run(argv, check=False, **kwargs)


#: A port nothing listens on, for tests that run a CLI whose ``doctor`` would
#: otherwise read this machine's live bus. ``config.load`` defaults ``bus.port``
#: to 58800 -- the development default -- so a case that runs ``doctor`` on a
#: laptop with a bus running passes, and the same case on a CI runner (no bus)
#: fails with ``result: fail``. Neither outcome is about the code under test.
#:
#: Why a *pinned* number instead of "find a free one": a free port can be taken
#: between the probe and the child's connect. Port 9 (``discard``) is reserved
#: and never listens on either platform, so the answer is the same every run.
DEAD_BUS = {"host": "127.0.0.1", "port": 9, "timeout_s": 0.2}


def bus_off(cfg: dict) -> dict:
    """``cfg`` with the engine bus pointed at :data:`DEAD_BUS`."""
    cfg = dict(cfg)
    cfg["bus"] = dict(DEAD_BUS)
    return cfg
