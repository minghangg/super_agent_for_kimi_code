"""Agent runtimes: who executes a session (#206).

This package holds **the protocol only**. The Kimi Code implementation stays
where it is — ``bus.py`` (reads), ``dispatch_cli.py`` (create/send), ``console.py``
(control) — because moving those three is a separate, larger change (each is
already over the 300-line target and owes a cleanup on touch, per
``rules/charters/worker.md`` §3.1.1).

What the protocol is for
------------------------
``bus.py`` already unified the **read** side: its docstring states that every
read consumer goes through it rather than choosing a path itself. The **write**
side has no such point: ``dispatch_cli`` creates and sends, ``console``
controls, ``sessions_ledger`` records, and four other modules speak the Kimi
API directly (measured: 7 files at code level — ``dispatch_cli``, ``console``
and ``sessions_ledger`` above plus those four; a literal grep finds 10 because
3 more mention the path only in docstrings — the table is in
``docs/architecture/runtimes.md``). This file names the operations so the write
side can be pulled behind one boundary one method at a time.

Read-only backends are a different contract
-------------------------------------------
``launcher_parts/backends.py::SessionBackend`` answers "what is it" and must
never "make it so" — its ``restore`` raises by contract, because reading must
not revive an archived session. :class:`Runtime` is the opposite side: it is the
one allowed to act. Keeping the two names apart matters, because a single
interface that both reads and acts invites the read path to act when convenient.

Unsupported is an explicit failure
----------------------------------
``launcher_parts.backends.UnsupportedCapability`` already distinguishes "this
backend will never have it" (a contract answer the caller may route around) from
``NotImplementedError`` ("a bug in progress"). New runtimes reuse that class
rather than inventing a second spelling.

The production runtime is registered (P6-3)
-------------------------------------------
:data:`RUNTIME_NAMES` starts with the real implementation,
``runtimes.kimi_code.KimiCodeRuntime``. It wraps ``dispatch_cli``/``direct``;
nothing is re-implemented (the mapping table is in
``docs/architecture/runtimes.md``). An empty registry used to stand for
"extensibility" - a capability that was never wired - and this replaces it with
the only honest proof: a registered object that ``check_runtime`` inspects.

A future runtime registers one entry here and implements the same eight verbs.
It does **not** need a branch in any caller: callers ask
:func:`build_runtime` by name.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

#: Operations a runtime must answer. Order matches :class:`Runtime`.
RUNTIME_METHODS = ("start_session", "send", "wait", "steer", "abort", "archive",
                   "status", "profile")

#: Registered runtime names → implementations. ``kimi_code`` is first: it is the
#: one production runtime, not a placeholder.
RUNTIME_NAMES: dict[str, type] = {}

#: The default a project runs when its spec names none.
DEFAULT_RUNTIME = "kimi_code"


class Runtime(Protocol):
    """One agent runtime: create sessions, drive turns, control lifecycle.

    Method names are new; they do **not** mirror the current function names in
    ``dispatch_cli`` (``create_session``, ``run_turn``, ``wait_rounds``) because
    those are already public and changing them would break callers. The mapping
    is recorded as a table in ``docs/architecture/runtimes.md`` instead.

    Every method that changes remote state must raise on failure. Returning
    ``None`` or an empty result on failure reads as success to every caller that
    only inspects the return value.

    **Not runtime-checkable, on purpose.** ``isinstance(x, Runtime)`` raises
    ``TypeError``. ``@runtime_checkable`` compares method *names* only, never
    signatures, so an object whose ``send`` takes one argument would be accepted
    — a false green. Shape questions go through :func:`check_runtime`.
    """

    #: Stable name of this runtime, used in configuration and in logs.
    provider: str

    def start_session(self, name: str, *, cwd: str, prompt: str = "") -> str:
        """Create a session and return its id; raise if none was created.

        ``prompt`` empty means "create only" — the warmup-free form the
        two-command creation in ``session_contract`` §7 relies on.
        """

    def send(self, sid: str, text: str) -> None:
        """Deliver one turn of text; raise if it was not delivered.

        Delivery is not completion. ``session_contract`` §6 requires an
        independent signal (``busy=`` or a ``task`` event) before anyone may say
        "the other side has it".
        """

    def wait(self, sid: str, *, timeout_s: float) -> dict:
        """Block until the turn settles or ``timeout_s`` elapses.

        A timeout is a result, not an exception: the caller decides whether to
        retry, keep waiting or fail. Returning ``{}`` for "timed out" is
        forbidden — see the module docstring in ``runtimes`` and
        ``rules/shared/rules/fail_loud.md`` §2.3.
        """

    def steer(self, sid: str, text: str) -> None:
        """Fold text into the running turn; raise if the runtime cannot steer."""

    def abort(self, sid: str) -> None:
        """Stop the running turn; raise if nothing was stopped."""

    def archive(self, sid: str) -> None:
        """Archive the session; raise if it is still live afterwards."""

    def status(self, sid: str) -> dict:
        """Current state: busy, archived, pending interaction.

        Must answer the three-way question honestly — ``bus.py`` exists because
        "daemon up but data plane empty" was being read as live. A runtime that
        cannot tell must say so, not answer with an empty dict.
        """

    def profile(self, sid: str, *, model: str = "", effort: str = "",
                permission: str = "") -> dict:
        """Change the session's model / effort / permission; return the result.

        ``console.py`` already exposes this as a control-plane command, so a
        runtime that claims completeness must answer it too. An empty argument
        means "leave that axis unchanged". A runtime that cannot change
        profiles raises ``UnsupportedCapability`` — it must not silently keep
        the old profile and report success.
        """


def register(name: str, implementation: type) -> None:
    """Add one runtime. Re-registering replaces it, so a test can stand in."""
    key = str(name).strip().lower()
    if not key:
        raise ValueError("runtime 名不能为空")
    if not implementation:
        raise TypeError("runtime 实现不能为空")
    RUNTIME_NAMES[key] = implementation


def build_runtime(name: str = "", **options):
    """The runtime named by ``name`` (default :data:`DEFAULT_RUNTIME`).

    An unknown name raises ``UnsupportedCapability`` - a missing runtime must
    never fall back to Kimi, because that would run a project's work on somebody
    else's runtime.
    """
    from ..launcher_parts.backends import UnsupportedCapability

    key = str(name or DEFAULT_RUNTIME).strip().lower()
    implementation = RUNTIME_NAMES.get(key)
    if implementation is None:
        raise UnsupportedCapability(f"runtime:{key}", "agent_runtime")
    return implementation(**options)


@runtime_checkable
class SessionRef(Protocol):
    """Identity of one session, independent of who runs it.

    ``sid`` is the runtime's own id; ``key`` is the local session key the fleet
    uses (``wk-``/``qa-``/…). The two are different namespaces and neither is
    derived from the other.
    """

    sid: str
    key: str


def check_runtime(runtime) -> list[str]:
    """Problems with ``runtime`` as a :class:`Runtime`; empty means fine.

    Shape only — which methods exist and are callable. Nothing is called, so no
    session is created and no budget is spent. ``isinstance`` is deliberately
    not used: see :class:`Runtime` for why ``@runtime_checkable`` would answer a
    weaker question.
    """
    missing = [name for name in RUNTIME_METHODS
               if not callable(getattr(runtime, name, None))]
    if not missing:
        return []
    label = getattr(runtime, "provider", "") or type(runtime).__name__
    return [f"{label} 不是完整的 Runtime：缺可调用方法 {', '.join(missing)}"]


#: Registered **last**: the runtime modules import this module's ``Runtime`` for
#: their own docstring/type reference, so importing them at the top is a cycle.
from .claude_code import ClaudeCodeRuntime
from .kimi_code import KimiCodeRuntime

register(DEFAULT_RUNTIME, KimiCodeRuntime)
register("claude_code", ClaudeCodeRuntime)

__all__ = [
    "DEFAULT_RUNTIME",
    "RUNTIME_METHODS",
    "RUNTIME_NAMES",
    "ClaudeCodeRuntime",
    "KimiCodeRuntime",
    "Runtime",
    "SessionRef",
    "build_runtime",
    "check_runtime",
    "register",
]
