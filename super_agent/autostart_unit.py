"""Unit and crontab text for the two POSIX autostart backends (#204).

Rendering is separated from running on purpose: the text is what the read-back
compares, and a ``systemctl`` that answers differently on another distro must
not be able to change what "correct" means. Every function here is pure, so the
whole file is testable on Windows where neither ``systemctl`` nor ``crontab``
exists.

Two shapes, one ``Spec``
-----------------------
``Spec`` (``autostart_startup``) already says *what to install*: a name, an
absolute ``.py`` path, args, a working directory. A systemd unit and a crontab
line are two ways to spell the same sentence, so both renderers take the same
input and the read-back re-renders instead of re-deriving.
"""
from __future__ import annotations

import shlex

from .autostart_startup import Spec

#: Marker that identifies a crontab line as ours. A user's crontab is shared with
#: everything else they run, so removal must never be "delete the line that looks
#: like ours" -- it must match this token and nothing else.
CRON_MARKER = "# safkc-autostart:"


def unit_name(name: str) -> str:
    """``<name>.service`` -- the file name and the systemctl argument are one."""
    return f"{name}.service"


def exec_start(spec: Spec, exe: str) -> str:
    """``ExecStart=`` value: interpreter, entry and args, each quoted if needed."""
    words = [str(exe)] + spec.entry_words() + [str(a) for a in spec.args]
    return " ".join(shlex.quote(w) for w in words)


def render_unit(spec: Spec, exe: str) -> str:
    """The ``.service`` file body. Content is time-free, so reinstall is idempotent.

    ``Restart=on-failure`` is stated rather than left to systemd's default
    (``no``): a login autostart that dies silently is the exact failure this
    module exists to make visible, and the read-back can then also assert the
    policy instead of only the path.

    ``StartLimitIntervalSec``/``StartLimitBurst`` cap that restart (#P4-1): the
    launcher now exits non-zero on a failed policy, and an uncapped
    ``Restart=on-failure`` would restart it forever on a fault retrying cannot
    fix. Five starts in ten minutes, then systemd leaves it in ``failed`` where
    ``doctor`` can see it.
    """
    lines = [
        "[Unit]",
        f"Description={spec.name} (SAFKC login autostart)",
        "After=network-online.target",
        "StartLimitIntervalSec=600",
        "StartLimitBurst=5",
        "",
        "[Service]",
        "Type=simple",
        f"WorkingDirectory={spec.workdir}",
        f"ExecStart={exec_start(spec, exe)}",
        "Restart=on-failure",
        "RestartSec=60",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


def verify_unit_text(spec: Spec, exe: str, text: str) -> list[str]:
    """Failures of a unit file against ``spec``; empty means "matches"."""
    fails: list[str] = []
    if text != render_unit(spec, exe):
        fails.append("unit 内容与期望不一致")
    if f"WorkingDirectory={spec.workdir}" not in text:
        fails.append(f"WorkingDirectory 不符：期望 {spec.workdir}")
    return fails


def render_cron_line(spec: Spec, exe: str) -> str:
    """One ``@reboot`` line, stamped with :data:`CRON_MARKER`.

    ``cd`` happens in the line itself: cron starts jobs in ``$HOME``, and the
    engine resolves its state files relative to the working directory, so "runs
    but in the wrong directory" is the same defect as "does not run".
    """
    cmd = " ".join(shlex.quote(w) for w in
                   [str(exe)] + spec.entry_words() + [str(a) for a in spec.args])
    return (f"@reboot cd {shlex.quote(str(spec.workdir))} && {cmd}  "
            f"{CRON_MARKER}{spec.name}")


def cron_lines(text: str, name: str) -> list[str]:
    """Every crontab line carrying ``name``'s marker, in order."""
    marker = f"{CRON_MARKER}{name}"
    return [ln for ln in text.splitlines() if ln.rstrip().endswith(marker)]


def strip_cron_entry(text: str, name: str) -> tuple[str, int]:
    """``(new_text, removed_count)`` with ``name``'s lines gone, others untouched."""
    marker = f"{CRON_MARKER}{name}"
    kept = [ln for ln in text.splitlines() if not ln.rstrip().endswith(marker)]
    removed = len(text.splitlines()) - len(kept)
    body = "\n".join(kept)
    return (body + "\n" if body else ""), removed


def upsert_cron_entry(text: str, name: str, line: str) -> tuple[str, int]:
    """``(new_text, removed_count)``: drop the old line for ``name``, append ``line``.

    Append rather than replace in place: the old line may sit under a comment
    block the user wrote for it, and rewriting at that offset would move it
    above the comment's scope.
    """
    body, removed = strip_cron_entry(text, name)
    if body and not body.endswith("\n"):
        body += "\n"
    return body + line + "\n", removed
