"""The AT questionnaire service as a launcher component (ISS-132 D).

Why this is its own module: the lifecycle is the whole content - bind, serve on a
daemon thread, then shut the port down and remove the pid file - and it shares
nothing with the consumer legs. It is also the leg whose failure is a **port**,
which is the one thing a reader needs to find quickly when a launcher will not
start.

Two rules travel with it:

**Bind before reporting ready.** ``serve`` binds on the caller's thread, so a
port already held raises where the component row can carry the reason instead of
disappearing inside a daemon thread.

**No transport by default.** The real console client is wired only when
``engine.at_send`` says so, the same rule as ``at_serve --allow-send``: an answer
leaving the machine is a decision, not a default.
"""
from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass
from pathlib import Path


# --------------------------------------------------------------------------- AT
@dataclass
class AtService:
    """The questionnaire server as a ``body(stop_event)`` service.

    Lifecycle: bind on a worker thread (so a port conflict is raised where the
    component can report it), serve on a daemon thread, then ``shutdown()`` +
    ``server_close()`` on stop. The pid file ``at_serve.serve`` writes is removed
    on the way out, because a stale one makes the next start look like a second
    instance - which is the one failure a link service must not produce.

    ``transport`` is injected and **None means no send is wired**: the real
    console client is opt-in through ``engine.at_send``, the same rule as
    ``at_serve --allow-send``. An answer leaving the machine is a decision, not a
    default.
    """

    root: Path
    port: int
    transport: object | None = None
    requirement_resolver: object | None = None
    binding_resolver: object | None = None
    _server: object | None = None
    _thread: threading.Thread | None = None

    def bind(self) -> None:
        from .. import at_serve, listener_config

        self._server = at_serve.serve(
            root=self.root, port=self.port, transport=self.transport,
            requirement_resolver=self.requirement_resolver,
            binding_resolver=self.binding_resolver)
        listener_config.note_bound(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        name="at-serve", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        from .. import listener_config

        server, self._server = self._server, None
        if server is not None:
            port = server.server_address[1]
            server.shutdown()
            server.server_close()
            listener_config.note_released(port)
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5.0)
        try:
            (Path(self.root) / "atserve" / "atserve.pid").unlink()
        except OSError:
            pass

    async def body(self, stop_event) -> None:
        await asyncio.to_thread(self.bind)
        try:
            await stop_event.wait()
        finally:
            await asyncio.to_thread(self.shutdown)


def build_at_service(cfg: dict, store, *, transport=None):
    """The AT service, or ``(None, reason)`` when the config turns it off."""
    from .. import at_serve, listener_config

    engine_cfg = cfg.get("engine") or {}
    switch = engine_cfg.get("at_service")
    bad = listener_config.enabled_problem("engine.at_service", switch)
    if bad:
        return None, bad
    if not listener_config.enabled(switch):
        return None, "at_service=off"
    raw_port = engine_cfg.get("at_question_port")
    port = at_serve.DEFAULT_PORT if raw_port in (None, "") else raw_port
    problem = listener_config.port_problem("engine.at_question_port", port)
    if problem:
        return None, problem
    port = int(port)
    transport = send_transport(engine_cfg, transport)
    service = AtService(root=Path(store.root), port=port, transport=transport,
                        requirement_resolver=_deployment_resolver(store, "requirement"),
                        binding_resolver=_deployment_resolver(store, "binding"))
    return service, ""


def send_transport(engine_cfg: dict, transport=None):
    """The send callable an **answer** service may use, or ``None``.

    One rule for both services that can accept an answer: the workbench page
    (#181) and the standalone questionnaire (:class:`AtService`). ``engine.at_send``
    is the opt-in — ``on``/``true``/``yes``/``1`` wires the repo's real console
    client, anything else leaves the transport ``None``, and a transport the
    caller passes wins over the config.

    **Why it is a function and not two copies of the condition**: the defect this
    fixes (#181 QA P0) was one service honouring ``at_send`` while the other never
    received a transport at all. Two branches would have let that happen again —
    the page stayed wired to ``None`` while the code "looked" configured, which is
    the failure mode :mod:`super_agent.fail_loud` is about.
    """
    if transport is not None:
        return transport
    if str((engine_cfg or {}).get("at_send") or "").lower() in (
            "1", "true", "yes", "on"):
        from .. import at_serve

        return at_serve._real_transport
    return None


def _deployment_resolver(store, which: str):
    """The same live lookups ``at_serve.run`` wires, bound to **this** state root.

    ``at_serve``'s own :func:`_deployment_resolvers` resolves both maps through
    configuration, which is right for a standalone service and wrong for a
    launcher started with ``--state-dir``: an isolated run would look up the AT
    binding in the production map and answer "no current AT session" for a
    question it just filed. Both lookups are therefore read from ``store.root``.
    """
    root = Path(store.root)
    if which == "requirement":
        def requirement(requirement_id):
            from .. import requirements

            return requirements.current(requirements.load_projection(root), requirement_id)
        return requirement

    def binding(record):
        from .. import session_map_store

        path = root / "issue_sessions.json"
        try:
            database = json.loads(session_map_store.read_text_shared(path))
        except (OSError, ValueError):
            database = {}
        if not isinstance(database, dict):
            database = {}
        for key in record.get("binding_keys") or [record.get("thread")]:
            entry = database.get(str(key)) or {}
            at = entry.get("at") if isinstance(entry, dict) else {}
            if isinstance(at, dict) and at.get("session"):
                return at
        return {}
    return binding


