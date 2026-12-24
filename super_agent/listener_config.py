"""Shared loopback listener rules: host, port, enabled and conflict probes.

Pure functions only: this module must not import ``launcher_parts`` (validation
imports it), and the launcher legs, read API and workbench page all ask it the
same questions. ``config_validation`` runs :func:`validate`; ``workbench_leg``
and ``readapi`` resolve their own section through :func:`section_settings`.
"""
from __future__ import annotations

import socket
import threading

#: Loopback hosts the listener legs accept.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

#: Values that switch a leg off (the historical vocabulary, kept verbatim).
OFF_VALUES = ("off", "none", "0", "false")
ON_VALUES = ("on", "true", "1", "yes")

DEFAULT_HOST = "127.0.0.1"
PORT_MIN = 1
PORT_MAX = 65535

#: The four loopback ports, in reading order: name, config key, default,
#: host key, enabled key, purpose.
PORTS = (
    ("wss_bus", "bus.port", 58800, "bus.host", None,
     "引擎与派单器之间的本地总线"),
    ("decide_watch", "engine.at_question_port", 58731, None, "engine.at_service",
     "AT 问答页／decide_watch"),
    ("readapi", "readapi.port", 58732, "readapi.host", "readapi.enabled",
     "launcher 只读 API"),
    ("workbench_ui", "workbench_ui.port", 58733, "workbench_ui.host",
     "workbench_ui.enabled", "本工作台页面"),
)

DEFAULTS = {key: default for _name, key, default, _h, _e, _r in PORTS}

_HELD_LOCK = threading.Lock()
_HELD_PORTS: set[int] = set()


def note_bound(port) -> None:
    """Record a port this process legitimately listens on (for conflict checks)."""
    try:
        value = int(port)
    except (TypeError, ValueError):
        return
    if PORT_MIN <= value <= PORT_MAX:
        with _HELD_LOCK:
            _HELD_PORTS.add(value)


def note_released(port) -> None:
    try:
        value = int(port)
    except (TypeError, ValueError):
        return
    with _HELD_LOCK:
        _HELD_PORTS.discard(value)


def held_ports() -> frozenset[int]:
    """Ports our own servers bound (current process, not external conflicts)."""
    with _HELD_LOCK:
        return frozenset(_HELD_PORTS)


def enabled(value, default: bool = True) -> bool:
    """``default`` when absent, else ``off`` vocabulary -> False, anything else True."""
    if value is None:
        return bool(default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in OFF_VALUES


def enabled_problem(path: str, value) -> str:
    """Why ``value`` is not a legal ``enabled`` spelling, or ``""``."""
    if value is None or isinstance(value, bool):
        return ""
    if not isinstance(value, str):
        return f"{path} 应为布尔值或 on/off 字符串，实际 {type(value).__name__}"
    text = value.strip().lower()
    if text in OFF_VALUES or text in ON_VALUES:
        return ""
    return (f"{path}={value!r} 不认识；可用：{', '.join(('on',) + OFF_VALUES)}")


def host_problem(path: str, value, *, loopback_hosts=LOOPBACK_HOSTS) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        return f"{path} 应为 loopback 主机字符串，实际 {type(value).__name__}"
    text = value.strip()
    if not text:
        return ""
    if text.lower() not in {str(host).lower() for host in loopback_hosts}:
        allowed = ", ".join(sorted(loopback_hosts))
        return f"{path} 只允许 loopback（{allowed}），实际 {text!r}"
    return ""


def port_problem(path: str, value, *, minimum: int = PORT_MIN,
                 maximum: int = PORT_MAX) -> str:
    """Refuse non-integers (``bool`` included) and out-of-range ports."""
    if value is None or value == "":
        return ""
    if isinstance(value, bool) or not isinstance(value, int):
        return f"{path} must be an integer, got {type(value).__name__} ({value!r})"
    if value < minimum or value > maximum:
        return f"{path} must be in {minimum}-{maximum}, got {value!r}"
    return ""


def _section(cfg: dict, section: str) -> dict:
    value = cfg.get(section)
    return value if isinstance(value, dict) else {}


def _body(cfg: dict, key: str) -> str:
    section, _, leaf = key.partition(".")
    if not leaf:
        return str((cfg or {}).get(section) or "")
    node = _section(cfg, section)
    return str(node.get(leaf) if node.get(leaf) is not None else "")


def validate(cfg: dict) -> None:
    """Raise ``ConfigError`` for any bad port, host or enabled value."""
    from .config_validation import ConfigError

    for key in DEFAULTS:
        problem = port_problem(key, _value(cfg, key))
        if problem:
            raise ConfigError(problem)
    for section in ("readapi", "workbench_ui"):
        node = cfg.get(section)
        if node is not None and not isinstance(node, dict):
            raise ConfigError(f"{section} must be an object")
        node = node or {}
        problem = host_problem(f"{section}.host", node.get("host"))
        if problem:
            raise ConfigError(problem)
        problem = enabled_problem(f"{section}.enabled", node.get("enabled"))
        if problem:
            raise ConfigError(problem)
    engine = cfg.get("engine") or {}
    if isinstance(engine, dict):
        problem = enabled_problem("engine.at_service", engine.get("at_service"))
        if problem:
            raise ConfigError(problem)


def _value(cfg: dict, key: str, default=None):
    section, _, leaf = key.partition(".")
    if not leaf:
        return (cfg or {}).get(section, default)
    node = (cfg or {}).get(section)
    if not isinstance(node, dict):
        return default
    value = node.get(leaf)
    return default if value is None else value


def section_settings(cfg: dict, section: str, default_port: int,
                     default_host: str = DEFAULT_HOST, *,
                     loopback_hosts=LOOPBACK_HOSTS,
                     port_key: str | None = None) -> tuple[str, int, str]:
    """``(host, port, problem)`` for one section; ``problem`` empty means usable."""
    node = (cfg or {}).get(section)
    if node is not None and not isinstance(node, dict):
        return default_host, default_port, (
            f"{section} 应是对象，实际 {type(node).__name__}")
    node = node or {}
    host = node.get("host")
    if host is None or host == "":
        host = default_host
    host_error = host_problem(f"{section}.host", host,
                              loopback_hosts=loopback_hosts)
    if host_error:
        return str(host), default_port, host_error
    port = node.get("port")
    key = port_key or f"{section}.port"
    if port is None or port == "":
        return str(host), int(default_port), ""
    error = port_problem(key, port)
    if error:
        return str(host), default_port, error
    return str(host), int(port), ""


def leg_enabled(cfg: dict, section: str) -> tuple[bool, str]:
    node = (cfg or {}).get(section)
    if node is not None and not isinstance(node, dict):
        return False, f"{section} 应是对象，实际 {type(node).__name__}"
    value = (node or {}).get("enabled")
    problem = enabled_problem(f"{section}.enabled", value)
    if problem:
        return False, problem
    return enabled(value), ""


def _probe(port: int, timeout: float = 0.25) -> bool:
    """Read-only TCP probe: something accepts connections on loopback."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            return sock.connect_ex(("127.0.0.1", int(port))) == 0
    except OSError:
        return False


def rows(cfg: dict, *, probe=None, self_ports=None, bound_ports=None,
         loopback_hosts=LOOPBACK_HOSTS) -> list[dict]:
    """One row per configured port, with enabled/listening/conflict verdicts.

    ``self_ports`` defaults to ports this process bound; ``bound_ports`` maps
    leg name -> port the current process still listens on (a value differing
    from the configured one is pending-restart information, not a conflict).
    """
    probe = _probe if probe is None else probe
    owned = set(held_ports() if self_ports is None else self_ports)
    bound = dict(bound_ports or {})
    declared_doc = cfg if isinstance(cfg, dict) else {}
    out = []
    for name, key, default, host_key, enabled_key, role in PORTS:
        raw_value = _value(declared_doc, key)
        raw_port = default if raw_value in (None, "") else raw_value
        host = _body(cfg, host_key) if host_key else DEFAULT_HOST
        host = host or DEFAULT_HOST
        is_enabled = True
        if enabled_key:
            if enabled_key == "engine.at_service":
                is_enabled = enabled((cfg.get("engine") or {}).get("at_service")
                                     if isinstance(cfg.get("engine"), dict) else None)
            else:
                is_enabled, _err = leg_enabled(cfg, enabled_key.split(".", 1)[0])
        port_problem_msg = port_problem(key, raw_port)
        host_problem_msg = (host_problem(host_key, host,
                                         loopback_hosts=loopback_hosts)
                            if host_key else "")
        valid = not (port_problem_msg or host_problem_msg)
        port = raw_port if valid else default
        listening = bool(is_enabled and valid and probe(port))
        state = "invalid" if not valid else ("enabled" if is_enabled else "disabled")
        if not valid:
            occupant = "unknown"
        elif not is_enabled:
            occupant = "none" if not listening else "external"
        elif port in owned:
            occupant = "self"
        elif listening:
            occupant = "external"
        else:
            occupant = "none"
        out.append({
            "name": name, "key": key, "value": port, "default": default,
            "declared": raw_value not in (None, ""), "role": role,
            "listening": listening, "host": host, "enabled": bool(is_enabled),
            "state": state, "occupant": occupant,
            "problem": port_problem_msg or host_problem_msg,
            "bound_port": bound.get(name),
            "pending_restart": bool(
                is_enabled and valid and name in bound
                and int(bound[name]) != int(port)),
        })
    by_port: dict[int, list[str]] = {}
    for row in out:
        if row["state"] == "enabled" and isinstance(row["value"], int):
            by_port.setdefault(row["value"], []).append(row["name"])
    for row in out:
        peers = [name for name in by_port.get(row["value"], [])
                 if name != row["name"]] if row["state"] == "enabled" else []
        row["conflicts"] = []
        if row["state"] == "disabled":
            row["status"] = "closed"
        elif row["state"] == "invalid":
            row["status"] = "invalid"
        elif peers:
            row["conflicts"].append({
                "kind": "config_duplicate", "port": row["value"],
                "legs": [row["name"], *peers],
                "message": f"配置内端口重复：{row['name']} 与 {'、'.join(peers)} "
                           f"都用 {row['value']}"})
            row["status"] = "conflict"
        elif row["occupant"] == "external":
            row["conflicts"].append({
                "kind": "port_in_use", "port": row["value"],
                "legs": [row["name"]],
                "message": f"端口 {row['value']} 被其他进程占用（归属未知，未杀进程）"})
            row["status"] = "conflict"
        elif row["pending_restart"]:
            row["status"] = "pending_restart"
        else:
            row["status"] = "ok" if row["occupant"] in ("self", "none") else row["occupant"]
    return out


def conflicts(cfg: dict, **kwargs) -> list[dict]:
    """Only the blocking conflict rows plus pending-restart notes."""
    found = []
    for row in rows(cfg, **kwargs):
        for item in row.get("conflicts") or []:
            found.append(item)
    return found


def warnings(cfg: dict, **kwargs) -> list[str]:
    """Human sentences for conflicts and pending restarts (never blocks closed legs)."""
    lines = []
    for row in rows(cfg, **kwargs):
        for item in row.get("conflicts") or []:
            lines.append(item["message"])
        if row.get("pending_restart"):
            lines.append(f"{row['name']} 配置端口改为 {row['value']}，"
                         f"当前进程仍占用旧端口 {row.get('bound_port')}：待重启生效")
        if row["state"] == "disabled":
            lines.append(f"{row['name']} 已关闭（不阻断；页面显示状态）")
        if row["state"] == "invalid" and row.get("problem"):
            lines.append(f"{row['name']}：{row['problem']}")
    return lines


__all__ = ["DEFAULTS", "DEFAULT_HOST", "LOOPBACK_HOSTS", "OFF_VALUES",
           "ON_VALUES", "PORTS", "PORT_MAX", "PORT_MIN", "conflicts",
           "enabled", "enabled_problem", "held_ports", "host_problem",
           "leg_enabled", "note_bound", "note_released", "port_problem",
           "rows", "section_settings", "validate", "warnings"]
