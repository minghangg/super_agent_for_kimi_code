"""Client for the shared event-bus daemon - the one bus every process talks to.

Protocol (``127.0.0.1:58800`` by default; the daemon binds loopback only):

* ``GET /healthz``                -> ``{ok, ready, boot_id, seq, connected, guardians, ...}``
* ``GET /events?since=&wait=``    -> long-poll, returns events with ``seq > since``
* ``POST /events/inject``         -> append one ``event.*`` frame
* ``POST /control/<verb>``        -> session control (send/steer/archive)

Two failure styles are kept apart on purpose, because the caller decides which
one it needs:

**Reads that can wait keep an answer.** ``healthz()`` never raises: a dead daemon
is ``{ok: False, error: ...}``, which is what a doctor/health probe wants.

**Reads that gate behaviour raise.** ``bus_get``/``bus_post`` raise
:class:`BusError`, and so do ``guardian_thresholds`` and :func:`threshold_map`.
A threshold read that cannot reach the daemon must **not** return ``{}``: an
empty registry would silently disable every heartbeat guard (``write_heartbeat``
returns early on an unknown name), which is the exact "healthy because nothing
is checked" failure the guardian table exists to prevent. Callers that want
"read it if you can" use ``bus_health`` and get ``None``.

The P5 topology is one daemon for a fleet of processes, so the port must be
**injected** (:data:`PORT` is the documented default, not a fallback chain).
``resolve_bus`` is the one place that decides what "no client supplied" means:
the legacy single-project host may mean its own in-process daemon module, a
headless project process may not - it refuses instead of guessing.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

#: The port the daemon listens on unless a deployment says otherwise. This is
#: the single source for the number: callers that need a default import it
#: instead of repeating the literal.
PORT = 58800


class BusError(RuntimeError):
    """The bus was required and could not answer. Never swallowed silently."""


def local_daemon():
    """The in-process daemon module - the legacy single-project host.

    Reachable only through :func:`resolve_bus`, which refuses it in headless
    mode. Keeping the import lazy matters: a pure client process must not pull
    ``wss_bus`` (and with it ``aiohttp``) into its interpreter.
    """
    from . import wss_bus

    return wss_bus


def resolve_bus(bus, *, headless: bool = False, role: str = "bus"):
    """Return the client to use, or refuse when the answer would be a guess.

    ``bus is not None`` -> the injected client, always.
    ``bus is None`` and ``headless`` -> raise. A headless project process is a
    client, never a daemon host; falling back to its own ``wss_bus`` module
    would make every heartbeat and every threshold read disappear into a
    module nobody serves.
    ``bus is None`` and not headless -> the legacy local host's own module,
    named here rather than imported ad hoc at each call site.
    """
    if bus is not None:
        return bus
    if headless:
        raise BusError(
            f"{role}: headless 模式必须注入共享 BusClient，拒绝回落本地 wss_bus")
    return local_daemon()


def threshold_map(bus, *, role: str = "guardian_thresholds") -> dict:
    """The heartbeat registry ``{name: (relative_path, threshold_s, writer)}``.

    Raises :class:`BusError` when the bus cannot answer or answers with an
    empty/odd table. **Never returns ``{}``** - see the module docstring.
    """
    fn = getattr(bus, "guardian_thresholds", None)
    if not callable(fn):
        raise BusError(f"{role}: 注入的 bus 没有 guardian_thresholds()")
    try:
        data = fn()
    except BusError:
        raise
    except Exception as exc:            # noqa: BLE001  every fault becomes one type
        raise BusError(
            f"{role}: 读心跳注册表失败（{type(exc).__name__}: {exc}）") from None
    if not isinstance(data, dict) or not data:
        raise BusError(f"{role}: 心跳注册表为空或形状不对（拒绝返回 {{}}）")
    return data


def boot_id_of(bus, *, role: str = "boot_id", local_empty: bool = False) -> str:
    """The daemon's boot id. An injected client that cannot answer raises.

    ``local_empty`` is the legacy local-host carve-out, and only that: the
    in-process module reports "not running" as ``None``/``""`` and a heartbeat
    may still be written with an empty boot id.
    """
    try:
        data = bus.bus_health()
    except Exception as exc:            # noqa: BLE001
        raise BusError(
            f"{role}: 共享 daemon 不可达（{type(exc).__name__}: {exc}）") from None
    if data is None:
        if local_empty:
            return ""
        raise BusError(f"{role}: 共享 daemon 不可达，拒绝用空 boot_id 冒充")
    return str((data or {}).get("boot_id") or "")


class BusClient:
    def __init__(self, host: str = "127.0.0.1", port: int = PORT,
                 timeout_s: float = 2.0):
        self.host = host
        self.port = int(port)
        self.timeout_s = float(timeout_s)

    @property
    def PORT(self) -> int:
        """The port this client is bound to, under the daemon's own name.

        ``decide_watch`` and the C2 leg read ``bus.PORT`` off whatever event
        source they were injected; a client has to answer the same attribute so
        it can be injected without a second code path.
        """
        return self.port

    @property
    def base(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _port_of(self, port: int | None) -> int:
        return int(port or self.port)

    def _request(self, path: str, *, data: bytes | None = None,
                 method: str = "GET", timeout: float | None = None,
                 port: int | None = None):
        url = f"http://{self.host}:{self._port_of(port)}{path}"
        headers = ({"Content-Type": "application/json"} if data is not None
                   else {})
        req = urllib.request.Request(url, data=data, method=method,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.URLError as exc:
            raise BusError(
                f"unreachable: {getattr(exc, 'reason', exc)}") from None
        except ValueError as exc:
            raise BusError(f"unexpected payload: {exc}") from None
        except OSError as exc:
            raise BusError(
                f"unreachable: {type(exc).__name__}: {exc}") from None

    @staticmethod
    def _object(path: str, data) -> dict:
        if not isinstance(data, dict):
            raise BusError(f"{path}: 响应不是 JSON 对象")
        return data

    def bus_get(self, path: str, timeout: float = 3.0,
                port: int | None = None) -> dict:
        """GET one route. Raises :class:`BusError` when it cannot be read."""
        return self._object(path, self._request(
            path, timeout=timeout or self.timeout_s, port=port))

    def bus_post(self, path: str, body: dict, timeout: float = 20.0,
                 port: int | None = None) -> dict:
        """POST one JSON body. Raises :class:`BusError`; no silent retry."""
        payload = json.dumps(body or {}).encode()
        return self._object(path, self._request(
            path, data=payload, method="POST",
            timeout=timeout or self.timeout_s, port=port))

    def bus_health(self, timeout: float | None = None,
                   port: int | None = None) -> dict | None:
        """``/healthz`` or ``None``. Never raises - a probe may be allowed to fail."""
        try:
            return self.bus_get("/healthz", timeout=timeout or self.timeout_s,
                                port=port)
        except BusError:
            return None

    def guardian_thresholds(self, *, timeout: float | None = None,
                            port: int | None = None) -> dict:
        """The daemon's heartbeat registry, rebuilt from ``/healthz.guardians``.

        The route publishes ``{heartbeat, threshold_s, writer, ...}`` per name -
        the same tuple ``wss_bus.guardian_thresholds`` returns - so a client can
        replace the module without a second registry format. Unreachable daemon,
        missing ``guardians``, or an empty result all raise: see the module
        docstring for why ``{}`` is not an answer.
        """
        data = self.bus_get("/healthz", timeout=timeout or self.timeout_s,
                            port=port)
        guardians = data.get("guardians")
        if not isinstance(guardians, dict):
            raise BusError("/healthz 没有 guardians 注册表")
        out: dict[str, tuple[str, float, str]] = {}
        for name, rec in guardians.items():
            if not isinstance(rec, dict):
                continue
            rel = str(rec.get("heartbeat") or "").strip()
            threshold = rec.get("threshold_s")
            if (not rel or isinstance(threshold, bool)
                    or not isinstance(threshold, (int, float)) or threshold <= 0):
                continue
            out[str(name)] = (rel, float(threshold), str(rec.get("writer") or ""))
        if not out:
            raise BusError("/healthz.guardians 解析后为空（拒绝返回 {}）")
        return out

    def healthz(self) -> dict:
        """Never raises. Returns the daemon payload or ``{ok: False, error: ...}``."""
        try:
            return self.bus_get("/healthz", timeout=self.timeout_s)
        except BusError as exc:
            return {"ok": False, "error": str(exc)}

    def events(self, since: int = 0, wait: float = 0.0, sid: str | None = None,
               limit: int = 200) -> dict:
        """Long-poll one batch. Raises ``BusError`` if the daemon is unreachable."""
        query = f"/events?since={int(since)}&wait={float(wait):.1f}&limit={int(limit)}"
        if sid:
            query += f"&sid={sid}"
        timeout = max(self.timeout_s, float(wait) + self.timeout_s)
        return self.bus_get(query, timeout=timeout)

    def inject(self, event_type: str, payload: dict) -> dict:
        """Append one file-class event. Callers must gate on ``dispatch_enabled``."""
        if not str(event_type).startswith("event."):
            raise BusError("event type must start with 'event.'")
        return self.bus_post("/events/inject",
                             {"event": event_type, "payload": payload or {}})
