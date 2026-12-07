"""Windows loopback bind policy: leave ``SO_REUSEADDR`` alone.

On Windows the flag lets a **second process bind a port that is already
listening**. Two services both exit 0, the second answers nothing, and every
link the first handed out breaks - that is why the three servers turned it off
in the first place. So this side does nothing at all, and the takeover refusal
stays exactly as it was.
"""
from __future__ import annotations


def apply_loopback_reuse(server) -> None:
    """No-op on Windows: turning the flag on is what allows the takeover."""


__all__ = ["apply_loopback_reuse"]
