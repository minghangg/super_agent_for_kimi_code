"""Discarding the body of a request whose method is refused (#81 M3, 4th round).

Why this module exists
----------------------
A 405 answer that never reads the request body breaks in two different ways, and
both were measured on this service before the code below existed:

* **the client's write aborts.** ``http.server`` speaks HTTP/1.0 by default and
  closes the connection right after the response. A client still sending its
  ``{}`` then gets an RST, and ``urllib`` raises ``ConnectionAbortedError``
  instead of reporting the 405 — 4 aborts in 160 requests.
* **a stalled client pins a thread for ever.** Reading the *declared* length
  blocks until those bytes arrive, and a client that declares 1 MiB and sends
  nothing never lets the answer out: no response in 6 s, and 50 such
  connections produced 50 extra threads.

So the drain needs both bounds, and they answer different questions:
:data:`MAX_DRAIN` caps *how much* is read, :data:`DRAIN_TIMEOUT` caps *how
long*. Neither alone is sufficient — that is the whole subject of this module.

The timeout is set on the **socket** and restored in a ``finally``. It is not a
``timeout`` class attribute on the handler: that would change how every normal
GET read behaves, which is a bigger change than the one this fixes.

The body is read to **discard** it, never parsed. A refused method must not
become a parser for untrusted input.
"""
from __future__ import annotations

#: Largest body a refused verb will drain. A cap rather than "read whatever it
#: claims": a client can declare any length, and reading it all would let one
#: request hold a thread.
MAX_DRAIN = 1 << 20

#: How long the drain may block, in seconds. ``rfile.read(n)`` waits for ``n``
#: declared bytes; a slow or stalled client never sends them, so without a
#: deadline the 405 is never answered.
DRAIN_TIMEOUT = 5.0


def drain_body(handler) -> int:
    """Read and discard the declared body; return how many bytes were taken.

    Never raises: a stalled client, a lying ``Content-Length`` and a broken
    socket all land in the same place, and the caller's answer (405) is due
    either way. The count is returned rather than logged so a test can tell
    "read the whole body" from "gave up at the deadline".
    """
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except (TypeError, ValueError):
        return 0
    if length <= 0:
        return 0
    want = min(length, MAX_DRAIN)
    connection = handler.connection
    try:
        previous = connection.gettimeout()
    except OSError:
        previous = None
    try:
        connection.settimeout(DRAIN_TIMEOUT)
        try:
            return len(handler.rfile.read(want))
        finally:
            connection.settimeout(previous)
    except (OSError, ValueError):
        # ``socket.timeout`` is an ``OSError``: a stalled client lands here and
        # still gets the 405, because the answer is the caller's job.
        return 0


__all__ = ["DRAIN_TIMEOUT", "MAX_DRAIN", "drain_body"]
