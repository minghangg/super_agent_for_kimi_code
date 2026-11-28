"""Text helpers shared by both Reporter screens: escape, clip, redact.

Split out of ``reporter_render`` (#144) when the second screen became its own
module: both screens print user-supplied text, so the escaping and the
credential masking must be one implementation, not one per module. Kept free of
any page structure so it can never form an import cycle with either screen.
"""
from __future__ import annotations

import html

# Longer than this after the prefix and the run is treated as a credential.
_SECRET_PREFIXES = ("github_pat_", "ghp_", "gho_", "ghs_", "ghu_", "ghr_",
                    "sk-", "AKIA")
_SECRET_MIN_BODY = 8


def _esc(text) -> str:
    return html.escape(str(text if text is not None else ""), quote=True)


def _mask(text) -> str:
    """Drop credential-shaped runs, prefix included.

    ``brief.redact`` keeps the prefix (``sk-<redacted>``); a page handed to a
    person should not carry the prefix of the secret that leaked either.
    """
    out = str(text or "")
    for prefix in _SECRET_PREFIXES:
        idx = 0
        while True:
            at = out.find(prefix, idx)
            if at < 0:
                break
            end = at + len(prefix)
            while end < len(out) and (out[end].isalnum() or out[end] in "_-"):
                end += 1
            if end - (at + len(prefix)) >= _SECRET_MIN_BODY:
                out = out[:at] + "<redacted>" + out[end:]
                idx = at + len("<redacted>")
            else:
                idx = end
    return out


def _clip(text, limit: int = 120) -> str:
    raw = " ".join(_mask(text).split())
    return raw if len(raw) <= limit else raw[: max(0, limit - 1)] + "…"
