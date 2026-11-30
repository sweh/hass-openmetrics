"""Declarative registry of the extended Telegraf metrics.

Every :class:`Spec` describes one Home Assistant entity: where its value comes
from (``requires``/``any_of`` families and a calculation), which resource scope
it belongs to and how it is presented. Metric semantics (gauge, cumulative
counter, rate) are defined here explicitly because the ``TYPE`` metadata of
Telegraf's Prometheus output is unreliable.
"""

import hashlib
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor.const import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfDataRate,
    UnitOfInformation,
    UnitOfTime,
)

from .telegraf_rates import non_negative, number

# Platforms
SENSOR = "sensor"
BINARY_SENSOR = "binary_sensor"

# Scopes (resources below a host)
HOST = "host"
IFACE = "iface"
DISK = "disk"
PSI = "psi"
UNIT = "unit"
WG_IFACE = "wg_iface"
WG_PEER = "wg_peer"
JAIL = "jail"
QUEUE = "queue"
PG = "pg"
REDIS = "redis"
REDIS_DB = "redis_db"
NGINX = "nginx"
HAPROXY = "haproxy"
RSPAMD_ACTION = "rspamd_action"
PLUGIN = "plugin"
OUTPUT = "output"

# Metric groups, selectable in the configuration and options flow
G_HOST = "telegraf_host"
G_PSI = "telegraf_psi"
G_NETWORK = "telegraf_network"
G_DISKIO = "telegraf_diskio"
G_SYSTEMD = "telegraf_systemd"
G_ACCOUNTING = "telegraf_systemd_accounting"
G_WIREGUARD = "telegraf_wireguard"
G_FAIL2BAN = "telegraf_fail2ban"
G_POSTFIX = "telegraf_postfix"
G_POSTGRESQL = "telegraf_postgresql"
G_REDIS = "telegraf_redis"
G_NGINX = "telegraf_nginx"
G_HAPROXY = "telegraf_haproxy"
G_RSPAMD = "telegraf_rspamd"
G_CLAMAV = "telegraf_clamav"
G_INTERNAL = "telegraf_internal"
G_MAINTENANCE = "telegraf_maintenance"

GROUPS: dict[str, tuple[str, str]] = {
    G_HOST: (
        "Host details (CPU, memory, swap, connection tracking)",
        "Host-Details (CPU, Speicher, Swap, Connection-Tracking)",
    ),
    G_PSI: ("Pressure stall information", "Pressure Stall Information"),
    G_NETWORK: ("Network interface counters", "Netzwerkschnittstellen-Zähler"),
    G_DISKIO: ("Disk I/O", "Laufwerks-I/O"),
    G_SYSTEMD: ("Systemd units", "Systemd-Units"),
    G_ACCOUNTING: ("Systemd resource accounting", "Systemd-Ressourcenabrechnung"),
    G_WIREGUARD: ("WireGuard", "WireGuard"),
    G_FAIL2BAN: ("Fail2ban counters and status", "Fail2ban-Zähler und Status"),
    G_POSTFIX: ("Postfix queues", "Postfix-Warteschlangen"),
    G_POSTGRESQL: ("PostgreSQL databases", "PostgreSQL-Datenbanken"),
    G_REDIS: ("Redis instances", "Redis-Instanzen"),
    G_NGINX: ("nginx", "nginx"),
    G_HAPROXY: ("HAProxy", "HAProxy"),
    G_RSPAMD: ("Rspamd", "Rspamd"),
    G_CLAMAV: ("ClamAV", "ClamAV"),
    G_INTERNAL: ("Telegraf self-monitoring", "Telegraf-Selbstüberwachung"),
    G_MAINTENANCE: ("Maintenance requests", "Wartungsanfragen"),
}
# Groups which are not selected by default as they create many entities
OPT_IN_GROUPS = frozenset({G_SYSTEMD, G_ACCOUNTING, G_INTERNAL})
GROUP_ORDER = tuple(GROUPS)

# Placeholder and name prefix of every scope
SCOPE_PLACEHOLDER = {
    IFACE: "interface",
    DISK: "disk",
    PSI: "pressure",
    UNIT: "unit",
    WG_IFACE: "interface",
    WG_PEER: "peer",
    JAIL: "jail",
    QUEUE: "queue",
    PG: "database",
    REDIS: "instance",
    REDIS_DB: "database",
    NGINX: "server",
    HAPROXY: "server",
    RSPAMD_ACTION: "action",
    PLUGIN: "plugin",
    OUTPUT: "output",
}
SCOPE_PREFIX: dict[str, tuple[str, str]] = {
    IFACE: ("Interface {interface}", "Schnittstelle {interface}"),
    DISK: ("Disk {disk}", "Laufwerk {disk}"),
    PSI: ("Pressure {pressure}", "Pressure {pressure}"),
    UNIT: ("Unit {unit}", "Unit {unit}"),
    WG_IFACE: ("WireGuard {interface}", "WireGuard {interface}"),
    WG_PEER: ("WireGuard peer {peer}", "WireGuard-Peer {peer}"),
    JAIL: ("Fail2ban {jail}", "Fail2ban {jail}"),
    QUEUE: ("Postfix queue {queue}", "Postfix-Warteschlange {queue}"),
    PG: ("PostgreSQL {database}", "PostgreSQL {database}"),
    REDIS: ("Redis {instance}", "Redis {instance}"),
    REDIS_DB: ("Redis {database}", "Redis {database}"),
    NGINX: ("nginx {server}", "nginx {server}"),
    HAPROXY: ("HAProxy {server}", "HAProxy {server}"),
    RSPAMD_ACTION: ("Rspamd action {action}", "Rspamd-Aktion {action}"),
    PLUGIN: ("Telegraf plugin {plugin}", "Telegraf-Plugin {plugin}"),
    OUTPUT: ("Telegraf output {output}", "Telegraf-Ausgabe {output}"),
}

# Unit state codes of Telegraf's systemd_units input (plugins/inputs/systemd_units)
ACTIVE_STATES = {
    0: "active",
    1: "reloading",
    2: "inactive",
    3: "failed",
    4: "activating",
    5: "deactivating",
}
LOAD_STATES = {
    0: "loaded",
    1: "stub",
    2: "not-found",
    3: "bad-setting",
    4: "error",
    5: "merged",
    6: "masked",
}
SUB_STATES = {
    0x00: "running", 0x01: "dead", 0x02: "start-pre", 0x03: "start",
    0x04: "exited", 0x05: "reload", 0x06: "stop", 0x07: "stop-watchdog",
    0x08: "stop-sigterm", 0x09: "stop-sigkill", 0x0A: "stop-post",
    0x0B: "final-sigterm", 0x0C: "failed", 0x0D: "auto-restart",
    0x0E: "condition", 0x0F: "cleaning", 0x10: "waiting",
    0x11: "reload-signal", 0x12: "reload-notify", 0x13: "final-watchdog",
    0x14: "dead-before-auto-restart", 0x15: "failed-before-auto-restart",
    0x16: "dead-resources-pinned", 0x17: "auto-restart-queued",
    0x20: "tentative", 0x21: "plugged", 0x30: "mounting",
    0x31: "mounting-done", 0x32: "mounted", 0x33: "remounting",
    0x34: "unmounting", 0x35: "remounting-sigterm", 0x36: "remounting-sigkill",
    0x37: "unmounting-sigterm", 0x38: "unmounting-sigkill", 0x50: "abandoned",
    0x60: "active", 0x70: "start-chown", 0x71: "start-post", 0x72: "listening",
    0x73: "stop-pre", 0x74: "stop-pre-sigterm", 0x75: "stop-pre-sigkill",
    0x76: "final-sigkill", 0x80: "activating", 0x81: "activating-done",
    0x82: "deactivating", 0x83: "deactivating-sigterm",
    0x84: "deactivating-sigkill", 0xA0: "elapsed",
}  # fmt: skip
STATE_ACTIVE, STATE_RELOADING, STATE_FAILED, STATE_ACTIVATING = 0, 1, 3, 4
LOAD_PROBLEMS = frozenset({2, 3, 4})
# Sub states of services which are waiting to be restarted after a failure
AUTO_RESTART_SUB_STATES = frozenset({0x0D, 0x15})
# Active states in which a unit has processes and resource accounting
RUNNING_STATES = frozenset({0, 1, 4, 5})
# A WireGuard peer is considered connected for this time after a handshake
WIREGUARD_HANDSHAKE_SECONDS = 180
# Tolerance for timestamps slightly in the future (clock differences)
FUTURE_TOLERANCE_SECONDS = 120

UNAVAILABLE = object()
ALL = "*"

_BYTES = UnitOfInformation.BYTES
_RATE = UnitOfDataRate.BYTES_PER_SECOND
_PCT = PERCENTAGE
_SEC = UnitOfTime.SECONDS
_MS = UnitOfTime.MILLISECONDS
_SIZE = SensorDeviceClass.DATA_SIZE
_DATA_RATE = SensorDeviceClass.DATA_RATE
_DURATION = SensorDeviceClass.DURATION
_TIMESTAMP = SensorDeviceClass.TIMESTAMP
_MEAS = SensorStateClass.MEASUREMENT
_TOTAL = SensorStateClass.TOTAL_INCREASING
_DIAG = EntityCategory.DIAGNOSTIC


# Calculation helpers
class Calc:
    """Calculation with the families whose counters have to be observed."""

    def __init__(
        self,
        function: Callable[[Any], Any],
        counters: tuple = (),
        window: float | None = None,
    ):
        """Initialize the calculation.

        With a ``window`` the counters are observed over that many seconds
        instead of between two polls (see ``RateTracker.observe_window``).
        """
        self.function = function
        self.counters = counters
        self.window = window

    def __call__(self, ctx: Any) -> Any:
        """Calculate the value."""
        return self.function(ctx)


def _scaled(value: float | None, scale: float) -> float | None:
    return None if value is None else value * scale


def gauge(family: str, scale: float = 1.0, whole: bool = False) -> Calc:
    """Return a non-negative gauge or cumulative counter value."""

    def calc(ctx: Any) -> Any:
        value = _scaled(non_negative(ctx.value(family)), scale)
        return int(value) if whole and value is not None else value

    return Calc(calc)


def signed(family: str, scale: float = 1.0) -> Calc:
    """Return any finite gauge value."""
    return Calc(lambda ctx: _scaled(number(ctx.value(family)), scale))


def percent(family: str, scale: float = 1.0) -> Calc:
    """Return a percentage; rounding errors are clamped, others are invalid."""

    def calc(ctx: Any) -> float | None:
        value = _scaled(number(ctx.value(family)), scale)
        if value is None or not -1.0 <= value <= 101.0:
            return None
        return min(max(value, 0.0), 100.0)

    return Calc(calc)


def rate(family: str, scale: float = 1.0, window: float | None = None) -> Calc:
    """Return the reset-aware rate of a counter per second."""
    return Calc(lambda ctx: _scaled(ctx.obs(family).rate, scale), (family,), window)


def latency(time_family: str, ops_family: str) -> Calc:
    """Return the average time per operation over the last interval."""

    def calc(ctx: Any) -> float | None:
        spent, ops = ctx.obs(time_family).delta, ctx.obs(ops_family).delta
        return spent / ops if spent is not None and ops else None

    return Calc(calc, (time_family, ops_family))


def delta_ratio(numerator: tuple[str, ...], families: tuple[str, ...]) -> Calc:
    """Return the share (in percent) of counters over the last interval."""

    def calc(ctx: Any) -> float | None:
        parts = [ctx.obs(family).delta for family in families]
        if any(part is None for part in parts):
            return None
        total = sum(parts)
        if not total:
            return None
        share = sum(ctx.obs(family).delta for family in numerator)
        return share / total * 100

    return Calc(calc, families)


def timestamp(family: str, scale: float = 1.0) -> Calc:
    """Return an epoch value as timezone-aware datetime (0 means never)."""

    def calc(ctx: Any) -> datetime | None:
        return _to_datetime(non_negative(ctx.value(family)), scale, ctx.now)

    return Calc(calc)


def _to_datetime(value: float | None, scale: float, now: datetime) -> datetime | None:
    if not value:
        return None
    moment = datetime.fromtimestamp(value * scale, UTC).replace(microsecond=0)
    if moment > now + timedelta(seconds=FUTURE_TOLERANCE_SECONDS):
        return None
    return moment


def total_of(family: str, function: Callable = sum) -> Calc:
    """Aggregate a family over all identities; partial results are not provided."""

    def calc(ctx: Any) -> Any:
        values = ctx.all_values(family)
        if not values:
            return None
        valid = [non_negative(value) for value in values.values()]
        if any(value is None for value in valid):
            return None
        return function(valid)

    return Calc(calc)


def _code(value: Any) -> int | None:
    code = non_negative(value)
    return int(code) if code is not None and code.is_integer() else None


def _active_code(ctx: Any) -> int | None:
    return _code(ctx.value("systemd_units_active_code"))


def _unit_problem(ctx: Any) -> bool | None:
    active = _active_code(ctx)
    load = _code(ctx.value("systemd_units_load_code"))
    sub = _code(ctx.value("systemd_units_sub_code"))
    if active is None and load is None:
        return None
    if active == STATE_FAILED or load in LOAD_PROBLEMS:
        return True
    return active == STATE_ACTIVATING and sub in AUTO_RESTART_SUB_STATES


def _unit_active(ctx: Any) -> bool | None:
    active = _active_code(ctx)
    return None if active is None else active in (STATE_ACTIVE, STATE_RELOADING)


def _unit_running(ctx: Any) -> bool:
    return _active_code(ctx) in RUNNING_STATES


def _unit_memory(family: str, zero_is_unset: bool = True) -> Calc:
    """Return memory values of a running unit (Telegraf reports unset ones as 0)."""

    def calc(ctx: Any) -> float | None:
        if not _unit_running(ctx):
            return None
        value = non_negative(ctx.value(family))
        if value is None or (zero_is_unset and value == 0):
            return None
        return value

    return Calc(calc)


def _unit_swap(family: str) -> Calc:
    def calc(ctx: Any) -> float | None:
        # Swap accounting is only trustworthy together with memory accounting
        if not _unit_running(ctx) or not non_negative(
            ctx.value("systemd_units_mem_current")
        ):
            return None
        return non_negative(ctx.value(family))

    return Calc(calc)


def _unit_pid(ctx: Any) -> int | None:
    pid = non_negative(ctx.value("systemd_units_pid"))
    return int(pid) if pid and _unit_running(ctx) else None


def _unit_errno(ctx: Any) -> int | None:
    value = number(ctx.value("systemd_units_status_errno"))
    return int(value) if value is not None and value >= 0 else None


def _unit_enter(ctx: Any) -> datetime | None:
    return _to_datetime(
        non_negative(ctx.value("systemd_units_active_enter_timestamp_us")),
        1e-6,
        ctx.now,
    )


def _unit_uptime(ctx: Any) -> int | None:
    entered = _unit_enter(ctx)
    if entered is None or _active_code(ctx) not in (STATE_ACTIVE, STATE_RELOADING):
        return None
    return max(int((ctx.now - entered).total_seconds()), 0)


def _failed_units(ctx: Any) -> int | None:
    codes = ctx.all_values("systemd_units_active_code")
    if not codes:
        return None
    return sum(1 for value in codes.values() if _code(value) == STATE_FAILED)


def _wg_handshake(ctx: Any) -> datetime | None:
    return _to_datetime(
        non_negative(ctx.value("wireguard_peer_latest_handshake")), 1.0, ctx.now
    )


def _wg_age(ctx: Any) -> float | None:
    handshake = _wg_handshake(ctx)
    if handshake is not None:
        return (ctx.now - handshake).total_seconds()
    if non_negative(ctx.value("wireguard_peer_latest_handshake")) == 0:
        return None
    return non_negative(ctx.value("wireguard_peer_handshake_age_seconds")) or None


def _wg_recent(ctx: Any) -> bool | None:
    age = _wg_age(ctx)
    if age is not None:
        return age <= WIREGUARD_HANDSHAKE_SECONDS
    if non_negative(ctx.value("wireguard_peer_latest_handshake")) == 0:
        return False
    return None


def _wg_has_handshake(ctx: Any) -> bool | None:
    flag = non_negative(ctx.value("wireguard_peer_has_handshake"))
    if flag is not None:
        return flag > 0
    latest = non_negative(ctx.value("wireguard_peer_latest_handshake"))
    return None if latest is None else latest > 0


def _flag(family: str, host: bool = False) -> Calc:
    def calc(ctx: Any) -> bool | None:
        value = non_negative(ctx.host(family) if host else ctx.value(family))
        return None if value is None else value > 0

    return Calc(calc)


def _text_label(family: str) -> Calc:
    def calc(ctx: Any) -> str | None:
        value = ctx.value(family)
        return value if isinstance(value, str) and value else None

    return Calc(calc)


def _conntrack(suffix: str) -> Calc:
    def calc(ctx: Any) -> float | None:
        for prefix in ("conntrack_ip_conntrack_", "conntrack_nf_conntrack_"):
            value = non_negative(ctx.host(prefix + suffix))
            if value is not None:
                return value
        return None

    return Calc(calc)


def _conntrack_pct(ctx: Any) -> float | None:
    count, limit = _conntrack("count")(ctx), _conntrack("max")(ctx)
    if count is None or not limit:
        return None
    return min(count / limit * 100, 100.0)


def _cpu(family: str) -> Calc:
    """Return the CPU share (aggregate preferred, average of cores otherwise)."""

    def calc(ctx: Any) -> float | None:
        values = ctx.host_dict(family)
        total = _pct(values.get("cpu-total"))
        if total is not None:
            return total
        cores = [
            v for k, v in values.items() if k != "cpu-total" and _pct(v) is not None
        ]
        return sum(_pct(v) for v in cores) / len(cores) if cores else None

    return Calc(calc)


def _pct(value: Any) -> float | None:
    result = number(value)
    if result is None or not -1.0 <= result <= 101.0:
        return None
    return min(max(result, 0.0), 100.0)


def _psi_family(ctx: Any) -> str:
    return "psi_" + ctx.identity.split("/")[0]


def _psi_pressure(ctx: Any) -> float | None:
    return _pct(ctx.value(_psi_family(ctx)))


def _psi_total(ctx: Any) -> float | None:
    value = non_negative(ctx.value(_psi_family(ctx)))
    # Cumulative stall time is exposed in microseconds
    return None if value is None else value / 1e6


def _disk_util(ctx: Any) -> float | None:
    value = _pct(ctx.value("diskio_io_util"))
    if value is not None:
        return value
    busy = ctx.obs("diskio_io_time").rate
    return None if busy is None else min(busy / 10, 100.0)


def _redis_memory_pct(ctx: Any) -> float | None:
    used, limit = (
        non_negative(ctx.value("redis_used_memory")),
        non_negative(ctx.value("redis_maxmemory")),
    )
    # A maxmemory of zero means that no limit is configured
    return None if used is None or not limit else used / limit * 100


def _redis_maxmemory(ctx: Any) -> float | None:
    return non_negative(ctx.value("redis_maxmemory")) or None


def _tasks_pct(ctx: Any) -> float | None:
    current = non_negative(ctx.value("systemd_accounting_tasks_current"))
    limit = non_negative(ctx.value("systemd_accounting_tasks_max"))
    return None if current is None or not limit else current / limit * 100


def _cpu_host_pct(ctx: Any) -> float | None:
    usage = ctx.obs("systemd_accounting_cpu_usage_ns").rate
    cpus = non_negative(ctx.host("system_n_cpus"))
    return None if usage is None or not cpus else usage / 1e9 * 100 / cpus


def _max_age(ctx: Any) -> float | None:
    return total_of("postfix_queue_age", max)(ctx)


# Entity specification
@dataclass(frozen=True)
class Spec:
    """Specification of one entity."""

    key: str
    scope: str
    group: str
    name: tuple[str, str]
    calc: Calc
    requires: tuple[str, ...] = ()
    any_of: tuple[str, ...] = ()
    platform: str = SENSOR
    device_class: Any = None
    state_class: Any = None
    unit: Any = None
    suggested_unit: Any = None
    precision: int | None = None
    enabled_by_default: bool = True
    diagnostic: bool = False
    when: Callable[[str], bool] | None = None
    gates: tuple[tuple[str, Callable[[str], str]], ...] = ()
    options: tuple[str, ...] | None = None
    icon: str | None = None

    def full_name(self, language: int) -> str:
        """Return the translated entity name template."""
        prefix = SCOPE_PREFIX.get(self.scope)
        label = self.name[language]
        return f"{prefix[language]} – {label}" if prefix else label

    def applies(self, identity: str) -> bool:
        """Return True if the spec applies to the identity."""
        return self.when is None or self.when(identity)


SPECS: list[Spec] = []


def _add(
    key: str,
    scope: str,
    group: str,
    en: str,
    de: str,
    calc: Calc,
    requires: tuple[str, ...] = (),
    **kwargs: Any,
) -> None:
    if "any_of" not in kwargs and not requires:
        raise ValueError(f"Spec {key} has no source family")
    SPECS.append(Spec(key, scope, group, (en, de), calc, requires, **kwargs))


def _sensor(key, scope, group, en, de, calc, requires=(), **kwargs):
    _add(key, scope, group, en, de, calc, requires, **kwargs)


def _gate(family: str, mapper: Callable[[str], str] = lambda _: "") -> tuple:
    return ((family, mapper),)


# Host
for _key, _fam, _en, _de, _on in (
    ("cpu_user_pct", "cpu_usage_user", "CPU user", "CPU Benutzer", True),
    ("cpu_system_pct", "cpu_usage_system", "CPU system", "CPU System", True),
    ("cpu_iowait_pct", "cpu_usage_iowait", "CPU I/O wait", "CPU I/O-Wartezeit", True),
    ("cpu_nice_pct", "cpu_usage_nice", "CPU nice", "CPU Nice", False),
    ("cpu_idle_pct", "cpu_usage_idle", "CPU idle", "CPU Leerlauf", False),
    ("cpu_steal_pct", "cpu_usage_steal", "CPU steal", "CPU Steal", False),
):
    _sensor(_key, HOST, G_HOST, _en, _de, _cpu(_fam), (_fam,), unit=_PCT,
            state_class=_MEAS, precision=1, diagnostic=not _on)  # fmt: skip
for _key, _fam, _en, _de, _on in (
    ("memory_available_bytes", "mem_available", "Memory available", "Speicher verfügbar", True),
    ("memory_free_bytes", "mem_free", "Memory free", "Speicher frei", False),
    ("memory_cached_bytes", "mem_cached", "Memory cached", "Speicher im Cache", False),
    ("memory_buffered_bytes", "mem_buffered", "Memory buffered", "Speicher gepuffert", False),
    ("swap_total_bytes", "swap_total", "Swap total", "Swap gesamt", False),
):  # fmt: skip
    _sensor(_key, HOST, G_HOST, _en, _de, gauge(_fam), (_fam,), device_class=_SIZE,
            unit=_BYTES, suggested_unit=UnitOfInformation.GIBIBYTES,
            state_class=_MEAS, precision=2, diagnostic=not _on)  # fmt: skip
for _key, _fam, _en, _de in (
    ("swap_in_bytes", "swap_in", "Swapped in", "Eingelagert (Swap-in)"),
    ("swap_out_bytes", "swap_out", "Swapped out", "Ausgelagert (Swap-out)"),
):
    _sensor(_key, HOST, G_HOST, _en, _de, gauge(_fam), (_fam,), device_class=_SIZE,
            unit=_BYTES, suggested_unit=UnitOfInformation.GIBIBYTES,
            state_class=_TOTAL, precision=2, diagnostic=True)  # fmt: skip
_sensor("conntrack_count", HOST, G_HOST, "Connection tracking entries",
        "Connection-Tracking-Einträge", _conntrack("count"),
        any_of=("conntrack_ip_conntrack_count", "conntrack_nf_conntrack_count"),
        state_class=_MEAS)  # fmt: skip
_sensor("conntrack_max", HOST, G_HOST, "Connection tracking limit",
        "Connection-Tracking-Limit", _conntrack("max"),
        any_of=("conntrack_ip_conntrack_max", "conntrack_nf_conntrack_max"),
        state_class=_MEAS, diagnostic=True)  # fmt: skip
_sensor("conntrack_usage_pct", HOST, G_HOST, "Connection tracking usage",
        "Connection-Tracking-Auslastung", Calc(_conntrack_pct),
        any_of=("conntrack_ip_conntrack_count", "conntrack_nf_conntrack_count"),
        unit=_PCT, state_class=_MEAS, precision=1)  # fmt: skip

# Pressure stall information
_sensor("psi_pressure", PSI, G_PSI, "Stall share", "Stall-Anteil", Calc(_psi_pressure),
        any_of=("psi_cpu", "psi_memory", "psi_io"), unit=_PCT, state_class=_MEAS,
        precision=2, diagnostic=True,
        when=lambda i: not i.endswith("/total"))  # fmt: skip
_sensor("psi_stall_total", PSI, G_PSI, "Total stall time", "Stall-Zeit gesamt",
        Calc(_psi_total), any_of=("psi_cpu", "psi_memory", "psi_io"),
        device_class=_DURATION, unit=_SEC, state_class=_TOTAL, precision=1,
        diagnostic=True, when=lambda i: i.endswith("/total"))  # fmt: skip

# Network interfaces
for _key, _fam, _en, _de in (
    ("network_received_total", "net_bytes_recv", "Received total", "Empfangen gesamt"),
    ("network_sent_total", "net_bytes_sent", "Sent total", "Gesendet gesamt"),
):
    _sensor(_key, IFACE, G_NETWORK, _en, _de, gauge(_fam), (_fam,), device_class=_SIZE,
            unit=_BYTES, suggested_unit=UnitOfInformation.GIBIBYTES,
            state_class=_TOTAL, precision=2)  # fmt: skip
for _stem, _en, _de, _fam in (
    ("packets_received", "Packets received", "Pakete empfangen", "net_packets_recv"),
    ("packets_sent", "Packets sent", "Pakete gesendet", "net_packets_sent"),
    ("errors_in", "Receive errors", "Empfangsfehler", "net_err_in"),
    ("errors_out", "Transmit errors", "Sendefehler", "net_err_out"),
    ("drops_in", "Receive drops", "Empfangsverluste", "net_drop_in"),
    ("drops_out", "Transmit drops", "Sendeverluste", "net_drop_out"),
):
    _sensor(f"network_{_stem}_total", IFACE, G_NETWORK, f"{_en} total",
            f"{_de} gesamt", gauge(_fam), (_fam,), unit="packets",
            state_class=_TOTAL, diagnostic=True)  # fmt: skip
    _sensor(f"network_{_stem}_rate", IFACE, G_NETWORK, f"{_en} rate",
            f"{_de} Rate", rate(_fam), (_fam,), unit="packets/s",
            state_class=_MEAS, precision=2, diagnostic=True)  # fmt: skip

# Disk I/O
_PARTITION = re.compile(r"^(?P<parent>.+?)p?\d+$")


def is_partition(name: str, names: set[str]) -> bool:
    """Return True if name is a partition of another discovered block device."""
    match = _PARTITION.match(name)
    return bool(match and match["parent"] in names and match["parent"] != name)


# Resource selection. Only entities of selected resources of these high-cardinality
# scopes are registered. Without an explicit selection (e.g. existing config
# entries) systemd units and Telegraf plugins are opt-in, partitions are skipped.
FILTERED_SCOPES = (UNIT, IFACE, DISK, PG, PLUGIN, OUTPUT)
OPT_IN_SCOPES = (UNIT, PLUGIN, OUTPUT)


def selection_token(host: str, scope: str, identity: str) -> str:
    """Return the stable token of a filtered resource."""
    return f"{scope}|{host}|{identity}"


def is_selected(
    selection: frozenset[str] | None,
    host: str,
    scope: str,
    identity: str,
    siblings: Collection[str] = (),
) -> bool:
    """Return True if the entities of a resource are registered and calculated."""
    if scope not in FILTERED_SCOPES:
        return True
    if selection is not None:
        return selection_token(host, scope, identity) in selection
    if scope in OPT_IN_SCOPES:
        return False
    return not (scope == DISK and is_partition(identity, set(siblings)))


for _key, _fam, _en, _de in (
    ("disk_read_bytes_total", "diskio_read_bytes", "Read total", "Gelesen gesamt"),
    ("disk_write_bytes_total", "diskio_write_bytes", "Written total", "Geschrieben gesamt"),
):  # fmt: skip
    _sensor(_key, DISK, G_DISKIO, _en, _de, gauge(_fam), (_fam,), device_class=_SIZE,
            unit=_BYTES, suggested_unit=UnitOfInformation.GIBIBYTES,
            state_class=_TOTAL, precision=2)  # fmt: skip
for _key, _fam, _en, _de in (
    ("disk_read_throughput", "diskio_read_bytes", "Read throughput", "Lesedurchsatz"),
    ("disk_write_throughput", "diskio_write_bytes", "Write throughput", "Schreibdurchsatz"),
):  # fmt: skip
    _sensor(_key, DISK, G_DISKIO, _en, _de, rate(_fam), (_fam,), device_class=_DATA_RATE,
            unit=_RATE, suggested_unit=UnitOfDataRate.MEGABYTES_PER_SECOND,
            state_class=_MEAS, precision=2)  # fmt: skip
for _key, _fam, _en, _de in (
    ("disk_read_iops", "diskio_reads", "Read IOPS", "Lese-IOPS"),
    ("disk_write_iops", "diskio_writes", "Write IOPS", "Schreib-IOPS"),
):
    _sensor(_key, DISK, G_DISKIO, _en, _de, rate(_fam), (_fam,), unit="ops/s",
            state_class=_MEAS, precision=1)  # fmt: skip
for _key, _fam, _en, _de in (
    ("disk_reads_total", "diskio_reads", "Reads total", "Lesevorgänge gesamt"),
    ("disk_writes_total", "diskio_writes", "Writes total", "Schreibvorgänge gesamt"),
    ("disk_merged_reads_total", "diskio_merged_reads", "Merged reads total", "Zusammengeführte Lesevorgänge gesamt"),
    ("disk_merged_writes_total", "diskio_merged_writes", "Merged writes total", "Zusammengeführte Schreibvorgänge gesamt"),
):  # fmt: skip
    _sensor(_key, DISK, G_DISKIO, _en, _de, gauge(_fam), (_fam,), unit="ops",
            state_class=_TOTAL, diagnostic=True)  # fmt: skip
for _key, _fam, _en, _de in (
    ("disk_read_time_total", "diskio_read_time", "Read time total", "Lesezeit gesamt"),
    ("disk_write_time_total", "diskio_write_time", "Write time total", "Schreibzeit gesamt"),
    ("disk_io_time_total", "diskio_io_time", "Busy time total", "Aktivzeit gesamt"),
    ("disk_weighted_io_time_total", "diskio_weighted_io_time", "Weighted I/O time total", "Gewichtete I/O-Zeit gesamt"),
):  # fmt: skip
    _sensor(_key, DISK, G_DISKIO, _en, _de, gauge(_fam), (_fam,), device_class=_DURATION,
            unit=_MS, state_class=_TOTAL, diagnostic=True)  # fmt: skip
_sensor("disk_read_latency", DISK, G_DISKIO, "Average read latency",
        "Durchschnittliche Leselatenz", latency("diskio_read_time", "diskio_reads"),
        ("diskio_read_time", "diskio_reads"), device_class=_DURATION, unit=_MS,
        state_class=_MEAS, precision=2)  # fmt: skip
_sensor("disk_write_latency", DISK, G_DISKIO, "Average write latency",
        "Durchschnittliche Schreiblatenz", latency("diskio_write_time", "diskio_writes"),
        ("diskio_write_time", "diskio_writes"), device_class=_DURATION, unit=_MS,
        state_class=_MEAS, precision=2)  # fmt: skip
_sensor("disk_utilisation", DISK, G_DISKIO, "Utilisation", "Auslastung",
        Calc(_disk_util, ("diskio_io_time",)),
        any_of=("diskio_io_util", "diskio_io_time"), unit=_PCT, state_class=_MEAS,
        precision=1)  # fmt: skip
_sensor("disk_await", DISK, G_DISKIO, "Average wait time", "Durchschnittliche Wartezeit",
        gauge("diskio_io_await"), ("diskio_io_await",), device_class=_DURATION,
        unit=_MS, state_class=_MEAS, precision=2, diagnostic=True)  # fmt: skip
_sensor("disk_io_in_progress", DISK, G_DISKIO, "I/O operations in progress",
        "Laufende I/O-Operationen", gauge("diskio_iops_in_progress", whole=True),
        ("diskio_iops_in_progress",), state_class=_MEAS)  # fmt: skip

# Systemd units
_UNIT_SERVICE = lambda i: i.endswith(".service")  # noqa: E731
_CODES = ("systemd_units_active_code",)
_sensor("unit_active_state", UNIT, G_SYSTEMD, "State", "Zustand",
        Calc(lambda c: ACTIVE_STATES.get(_active_code(c))), _CODES,
        device_class=SensorDeviceClass.ENUM, options=tuple(ACTIVE_STATES.values()))  # fmt: skip
_sensor("unit_sub_state", UNIT, G_SYSTEMD, "Sub state", "Unterzustand",
        Calc(lambda c: SUB_STATES.get(_code(c.value("systemd_units_sub_code")))),
        ("systemd_units_sub_code",), diagnostic=True)  # fmt: skip
_sensor("unit_load_state", UNIT, G_SYSTEMD, "Load state", "Ladezustand",
        Calc(lambda c: LOAD_STATES.get(_code(c.value("systemd_units_load_code")))),
        ("systemd_units_load_code",), diagnostic=True)  # fmt: skip
_sensor("unit_active", UNIT, G_SYSTEMD, "Active", "Aktiv", Calc(_unit_active), _CODES,
        platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.RUNNING)  # fmt: skip
_sensor("unit_problem", UNIT, G_SYSTEMD, "Problem", "Problem", Calc(_unit_problem),
        any_of=(*_CODES, "systemd_units_load_code"), platform=BINARY_SENSOR,
        device_class=BinarySensorDeviceClass.PROBLEM)  # fmt: skip
for _key, _fam, _en, _de, _fn in (
    ("unit_memory_bytes", "systemd_units_mem_current", "Memory", "Speicher", _unit_memory),
    ("unit_memory_peak_bytes", "systemd_units_mem_peak", "Memory peak", "Speicher-Spitze", _unit_memory),
    ("unit_memory_available_bytes", "systemd_units_mem_avail", "Memory available", "Speicher verfügbar", _unit_memory),
    ("unit_swap_bytes", "systemd_units_swap_current", "Swap", "Swap", _unit_swap),
    ("unit_swap_peak_bytes", "systemd_units_swap_peak", "Swap peak", "Swap-Spitze", _unit_swap),
):  # fmt: skip
    _sensor(_key, UNIT, G_SYSTEMD, _en, _de, _fn(_fam), (_fam,), device_class=_SIZE,
            unit=_BYTES, suggested_unit=UnitOfInformation.MEBIBYTES,
            state_class=_MEAS, precision=1, diagnostic=True,
            when=_UNIT_SERVICE)  # fmt: skip
_sensor("unit_restarts", UNIT, G_SYSTEMD, "Restarts", "Neustarts",
        gauge("systemd_units_restarts", whole=True), ("systemd_units_restarts",),
        state_class=_TOTAL, diagnostic=True, when=_UNIT_SERVICE)  # fmt: skip
_sensor("unit_pid", UNIT, G_SYSTEMD, "Main PID", "Haupt-PID", Calc(_unit_pid),
        ("systemd_units_pid",), diagnostic=True, when=_UNIT_SERVICE)  # fmt: skip
_sensor("unit_status_errno", UNIT, G_SYSTEMD, "Status errno", "Status-Errno",
        Calc(_unit_errno), ("systemd_units_status_errno",), diagnostic=True, when=_UNIT_SERVICE)  # fmt: skip
_sensor("unit_active_since", UNIT, G_SYSTEMD, "Active since", "Aktiv seit",
        Calc(_unit_enter), ("systemd_units_active_enter_timestamp_us",),
        device_class=_TIMESTAMP, diagnostic=True, when=_UNIT_SERVICE)  # fmt: skip
_sensor("unit_uptime", UNIT, G_SYSTEMD, "Uptime", "Laufzeit", Calc(_unit_uptime),
        ("systemd_units_active_enter_timestamp_us", "systemd_units_active_code"),
        device_class=_DURATION, unit=_SEC, state_class=_MEAS, diagnostic=True, when=_UNIT_SERVICE)  # fmt: skip
_sensor("systemd_failed_units", HOST, G_SYSTEMD, "Systemd failed units",
        "Systemd fehlgeschlagene Units", Calc(_failed_units), _CODES,
        state_class=_MEAS)  # fmt: skip

# Systemd resource accounting
_ACC = "systemd_accounting_"
# Accounting counters are collected far less often than they are polled
CPU_RATE_WINDOW = 300.0
_sensor("unit_cpu_time_total", UNIT, G_ACCOUNTING, "CPU time total", "CPU-Zeit gesamt",
        gauge(_ACC + "cpu_usage_ns", 1e-9), (_ACC + "cpu_usage_ns",),
        device_class=_DURATION, unit=_SEC, state_class=_TOTAL, precision=1,
        diagnostic=True)  # fmt: skip
_sensor("unit_cpu_usage_pct", UNIT, G_ACCOUNTING, "CPU usage (of one CPU)",
        "CPU-Nutzung (eines CPU-Kerns)", rate(_ACC + "cpu_usage_ns", 1e-9 * 100, CPU_RATE_WINDOW),
        (_ACC + "cpu_usage_ns",), unit=_PCT, state_class=_MEAS, precision=1)  # fmt: skip
_sensor("unit_cpu_usage_host_pct", UNIT, G_ACCOUNTING, "CPU usage (of all CPUs)",
        "CPU-Nutzung (aller CPU-Kerne)", Calc(_cpu_host_pct, (_ACC + "cpu_usage_ns",), CPU_RATE_WINDOW),
        (_ACC + "cpu_usage_ns",), unit=_PCT, state_class=_MEAS, precision=2,
        diagnostic=True)  # fmt: skip
_sensor("unit_tasks", UNIT, G_ACCOUNTING, "Tasks", "Tasks",
        gauge(_ACC + "tasks_current", whole=True), (_ACC + "tasks_current",),
        state_class=_MEAS, diagnostic=True)  # fmt: skip
_sensor("unit_tasks_max", UNIT, G_ACCOUNTING, "Tasks limit", "Task-Limit",
        gauge(_ACC + "tasks_max", whole=True), (_ACC + "tasks_max",),
        state_class=_MEAS, diagnostic=True)  # fmt: skip
_sensor("unit_tasks_pct", UNIT, G_ACCOUNTING, "Task usage", "Task-Auslastung",
        Calc(_tasks_pct), (_ACC + "tasks_current", _ACC + "tasks_max"), unit=_PCT,
        state_class=_MEAS, precision=1, diagnostic=True)  # fmt: skip
for _stem, _en, _de, _fam, _on in (
    ("io_read", "Disk read", "Lesen (Laufwerk)", "io_read_bytes", True),
    ("io_write", "Disk write", "Schreiben (Laufwerk)", "io_write_bytes", True),
    ("ip_ingress", "Network ingress", "Netzwerk eingehend", "ip_ingress_bytes", True),
    ("ip_egress", "Network egress", "Netzwerk ausgehend", "ip_egress_bytes", True),
):  # fmt: skip
    _sensor(f"unit_{_stem}_total", UNIT, G_ACCOUNTING, f"{_en} total", f"{_de} gesamt",
            gauge(_ACC + _fam), (_ACC + _fam,), device_class=_SIZE, unit=_BYTES,
            suggested_unit=UnitOfInformation.MEBIBYTES, state_class=_TOTAL,
            precision=1, diagnostic=True)  # fmt: skip
    _sensor(f"unit_{_stem}_rate", UNIT, G_ACCOUNTING, f"{_en} rate", f"{_de} Rate",
            rate(_ACC + _fam), (_ACC + _fam,), device_class=_DATA_RATE, unit=_RATE,
            suggested_unit=UnitOfDataRate.KILOBYTES_PER_SECOND, state_class=_MEAS,
            precision=1, diagnostic=not _on)  # fmt: skip
for _stem, _en, _de, _fam, _unit in (
    ("io_read_ops", "Disk read operations", "Lesevorgänge (Laufwerk)", "io_read_operations", "ops"),
    ("io_write_ops", "Disk write operations", "Schreibvorgänge (Laufwerk)", "io_write_operations", "ops"),
    ("ip_ingress_packets", "Network ingress packets", "Netzwerk-Pakete eingehend", "ip_ingress_packets", "packets"),
    ("ip_egress_packets", "Network egress packets", "Netzwerk-Pakete ausgehend", "ip_egress_packets", "packets"),
):  # fmt: skip
    _sensor(f"unit_{_stem}_total", UNIT, G_ACCOUNTING, f"{_en} total", f"{_de} gesamt",
            gauge(_ACC + _fam), (_ACC + _fam,), unit=_unit, state_class=_TOTAL,
            diagnostic=True)  # fmt: skip
    _sensor(f"unit_{_stem}_rate", UNIT, G_ACCOUNTING, f"{_en} rate", f"{_de} Rate",
            rate(_ACC + _fam), (_ACC + _fam,), unit=f"{_unit}/s", state_class=_MEAS,
            precision=2, diagnostic=True)  # fmt: skip

# WireGuard
_wg_gate = _gate("wireguard_up", lambda i: i.split("/")[0])
_sensor("wg_up", WG_IFACE, G_WIREGUARD, "Metrics collection", "Metrik-Erfassung",
        _flag("wireguard_up"), ("wireguard_up",), platform=BINARY_SENSOR,
        diagnostic=True)  # fmt: skip
_sensor("wg_peers", WG_IFACE, G_WIREGUARD, "Peers", "Peers",
        gauge("wireguard_peers", whole=True), ("wireguard_peers",), state_class=_MEAS,
        gates=_wg_gate)  # fmt: skip
_sensor("wg_peers_with_handshake", WG_IFACE, G_WIREGUARD, "Peers with handshake",
        "Peers mit Handshake", gauge("wireguard_peers_with_handshake", whole=True),
        ("wireguard_peers_with_handshake",), state_class=_MEAS, diagnostic=True, gates=_wg_gate)  # fmt: skip
for _stem, _en, _de, _fam in (
    ("rx", "Received", "Empfangen", "wireguard_rx_bytes"),
    ("tx", "Sent", "Gesendet", "wireguard_tx_bytes"),
):
    _sensor(f"wg_{_stem}_total", WG_IFACE, G_WIREGUARD, f"{_en} total", f"{_de} gesamt",
            gauge(_fam), (_fam,), device_class=_SIZE, unit=_BYTES,
            suggested_unit=UnitOfInformation.MEBIBYTES, state_class=_TOTAL,
            precision=1, gates=_wg_gate)  # fmt: skip
    _sensor(f"wg_{_stem}_rate", WG_IFACE, G_WIREGUARD, f"{_en} rate", f"{_de} Rate",
            rate(_fam), (_fam,), device_class=_DATA_RATE, unit=_RATE,
            suggested_unit=UnitOfDataRate.KILOBYTES_PER_SECOND, state_class=_MEAS,
            precision=1, diagnostic=True, gates=_wg_gate)  # fmt: skip
    _sensor(f"wg_peer_{_stem}_total", WG_PEER, G_WIREGUARD, f"{_en} total", f"{_de} gesamt",
            gauge(_fam.replace("wireguard_", "wireguard_peer_")),
            (_fam.replace("wireguard_", "wireguard_peer_"),), device_class=_SIZE,
            unit=_BYTES, suggested_unit=UnitOfInformation.MEBIBYTES,
            state_class=_TOTAL, precision=1, gates=_wg_gate)  # fmt: skip
    _sensor(f"wg_peer_{_stem}_rate", WG_PEER, G_WIREGUARD, f"{_en} rate", f"{_de} Rate",
            rate(_fam.replace("wireguard_", "wireguard_peer_")),
            (_fam.replace("wireguard_", "wireguard_peer_"),), device_class=_DATA_RATE,
            unit=_RATE, suggested_unit=UnitOfDataRate.KILOBYTES_PER_SECOND,
            state_class=_MEAS, precision=1, gates=_wg_gate)  # fmt: skip
_sensor("wg_peer_last_handshake", WG_PEER, G_WIREGUARD, "Last handshake",
        "Letzter Handshake", Calc(_wg_handshake), ("wireguard_peer_latest_handshake",),
        device_class=_TIMESTAMP, gates=_wg_gate)  # fmt: skip
_sensor("wg_peer_handshake_age", WG_PEER, G_WIREGUARD, "Handshake age", "Handshake-Alter",
        Calc(_wg_age), any_of=("wireguard_peer_latest_handshake", "wireguard_peer_handshake_age_seconds"),
        device_class=_DURATION, unit=_SEC, state_class=_MEAS, precision=0,
        diagnostic=True, gates=_wg_gate)  # fmt: skip
_sensor("wg_peer_recent_handshake", WG_PEER, G_WIREGUARD, "Recent handshake",
        "Aktueller Handshake", Calc(_wg_recent),
        any_of=("wireguard_peer_latest_handshake", "wireguard_peer_handshake_age_seconds"),
        platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.CONNECTIVITY,
        gates=_wg_gate)  # fmt: skip
_sensor("wg_peer_has_handshake", WG_PEER, G_WIREGUARD, "Handshake completed once",
        "Handshake jemals erfolgt", Calc(_wg_has_handshake),
        any_of=("wireguard_peer_has_handshake", "wireguard_peer_latest_handshake"),
        platform=BINARY_SENSOR, diagnostic=True, gates=_wg_gate)  # fmt: skip

# Fail2ban
_f2b_gate = _gate("fail2ban_up", lambda i: i)
_f2b_all = _gate("fail2ban_up", lambda i: ALL)
_sensor("fail2ban_up", JAIL, G_FAIL2BAN, "Status collected", "Status erfasst",
        _flag("fail2ban_up"), ("fail2ban_up",), platform=BINARY_SENSOR,
        diagnostic=True)  # fmt: skip
for _stem, _en, _de in (
    ("banned", "Banned total", "Gesperrt gesamt"),
    ("failed", "Failed total", "Fehlgeschlagen gesamt"),
):
    _fam = f"fail2ban_{_stem}_total"
    _sensor(f"fail2ban_{_stem}_cumulative", JAIL, G_FAIL2BAN, _en, _de, gauge(_fam, whole=True),
            (_fam,), unit="events", state_class=_TOTAL, gates=_f2b_gate)  # fmt: skip
    _sensor(f"fail2ban_{_stem}_cumulative_sum", HOST, G_FAIL2BAN, f"Fail2ban {_en.lower()} (all jails)",
            f"Fail2ban {_de} (alle Jails)", total_of(_fam), (_fam,), unit="events",
            state_class=_TOTAL, gates=_f2b_all)  # fmt: skip

# Postfix
_sensor("postfix_queue_length", QUEUE, G_POSTFIX, "Messages", "Nachrichten",
        gauge("postfix_queue_length", whole=True), ("postfix_queue_length",),
        unit="messages", state_class=_MEAS)  # fmt: skip
_sensor("postfix_queue_size", QUEUE, G_POSTFIX, "Size", "Größe", gauge("postfix_queue_size"),
        ("postfix_queue_size",), device_class=_SIZE, unit=_BYTES,
        suggested_unit=UnitOfInformation.KILOBYTES, state_class=_MEAS, precision=1)  # fmt: skip
_sensor("postfix_queue_age", QUEUE, G_POSTFIX, "Oldest message age", "Alter der ältesten Nachricht",
        gauge("postfix_queue_age"), ("postfix_queue_age",), device_class=_DURATION,
        unit=_SEC, state_class=_MEAS, precision=0)  # fmt: skip
_sensor("postfix_total_length", HOST, G_POSTFIX, "Postfix queued messages",
        "Postfix Nachrichten in Warteschlangen", total_of("postfix_queue_length"),
        ("postfix_queue_length",), unit="messages", state_class=_MEAS)  # fmt: skip
_sensor("postfix_total_size", HOST, G_POSTFIX, "Postfix queued size",
        "Postfix Größe der Warteschlangen", total_of("postfix_queue_size"),
        ("postfix_queue_size",), device_class=_SIZE, unit=_BYTES,
        suggested_unit=UnitOfInformation.KILOBYTES, state_class=_MEAS, precision=1)  # fmt: skip
_sensor("postfix_max_age", HOST, G_POSTFIX, "Postfix oldest queued message",
        "Postfix älteste Nachricht in Warteschlangen", Calc(_max_age),
        ("postfix_queue_age",), device_class=_DURATION, unit=_SEC, state_class=_MEAS,
        precision=0)  # fmt: skip

# PostgreSQL
_PG = "postgresql_"
_sensor("pg_connections", PG, G_POSTGRESQL, "Connections", "Verbindungen",
        gauge(_PG + "numbackends", whole=True), (_PG + "numbackends",), state_class=_MEAS)  # fmt: skip
_sensor("pg_cache_hit_ratio", PG, G_POSTGRESQL, "Cache hit ratio", "Cache-Trefferquote",
        delta_ratio((_PG + "blks_hit",), (_PG + "blks_hit", _PG + "blks_read")),
        (_PG + "blks_hit", _PG + "blks_read"), unit=_PCT, state_class=_MEAS, precision=1)  # fmt: skip
_sensor("pg_rollback_ratio", PG, G_POSTGRESQL, "Rollback ratio",
        "Rollback-Quote",
        delta_ratio((_PG + "xact_rollback",), (_PG + "xact_commit", _PG + "xact_rollback")),
        (_PG + "xact_commit", _PG + "xact_rollback"), unit=_PCT, state_class=_MEAS,
        precision=2, diagnostic=True)  # fmt: skip
for _stem, _fam, _en, _de, _unit, _on in (
    ("xact_commit", "xact_commit", "Commits", "Commits", "transactions", True),
    ("xact_rollback", "xact_rollback", "Rollbacks", "Rollbacks", "transactions", True),
    ("tup_returned", "tup_returned", "Tuples returned", "Tupel gelesen", "tuples", False),
    ("tup_fetched", "tup_fetched", "Tuples fetched", "Tupel abgerufen", "tuples", False),
    ("tup_inserted", "tup_inserted", "Tuples inserted", "Tupel eingefügt", "tuples", False),
    ("tup_updated", "tup_updated", "Tuples updated", "Tupel aktualisiert", "tuples", False),
    ("tup_deleted", "tup_deleted", "Tuples deleted", "Tupel gelöscht", "tuples", False),
):  # fmt: skip
    _sensor(f"pg_{_stem}_total", PG, G_POSTGRESQL, f"{_en} total", f"{_de} gesamt",
            gauge(_PG + _fam), (_PG + _fam,), unit=_unit, state_class=_TOTAL,
            diagnostic=True)  # fmt: skip
    _sensor(f"pg_{_stem}_rate", PG, G_POSTGRESQL, f"{_en} rate", f"{_de} Rate",
            rate(_PG + _fam), (_PG + _fam,), unit=f"{_unit}/s", state_class=_MEAS,
            precision=2, diagnostic=not _on)  # fmt: skip
for _stem, _fam, _en, _de, _unit, _on in (
    ("deadlocks", "deadlocks", "Deadlocks total", "Deadlocks gesamt", "deadlocks", True),
    ("conflicts", "conflicts", "Conflicts total", "Konflikte gesamt", "conflicts", False),
    ("temp_files", "temp_files", "Temporary files total", "Temporäre Dateien gesamt", "files", False),
    ("sessions", "sessions", "Sessions total", "Sitzungen gesamt", "sessions", False),
    ("sessions_abandoned", "sessions_abandoned", "Abandoned sessions total", "Abgebrochene Sitzungen gesamt", "sessions", False),
    ("sessions_fatal", "sessions_fatal", "Sessions terminated by fatal errors", "Sitzungen durch Fehler beendet", "sessions", False),
    ("sessions_killed", "sessions_killed", "Sessions killed by operator", "Sitzungen durch Operator beendet", "sessions", False),
    ("checksum_failures", "checksum_failures", "Checksum failures total", "Prüfsummenfehler gesamt", "failures", False),
):  # fmt: skip
    _sensor(f"pg_{_stem}_total", PG, G_POSTGRESQL, _en, _de, gauge(_PG + _fam, whole=True),
            (_PG + _fam,), unit=_unit, state_class=_TOTAL, diagnostic=not _on)  # fmt: skip
_sensor("pg_temp_bytes_total", PG, G_POSTGRESQL, "Temporary file volume total",
        "Temporäre Dateien Volumen gesamt", gauge(_PG + "temp_bytes"), (_PG + "temp_bytes",),
        device_class=_SIZE, unit=_BYTES, suggested_unit=UnitOfInformation.MEBIBYTES,
        state_class=_TOTAL, precision=1, diagnostic=True)  # fmt: skip
for _stem, _fam, _en, _de in (
    ("blk_read_time", "blk_read_time", "Block read time total", "Blocklesezeit gesamt"),
    ("blk_write_time", "blk_write_time", "Block write time total", "Blockschreibzeit gesamt"),
    ("session_time", "session_time", "Session time total", "Sitzungszeit gesamt"),
    ("active_time", "active_time", "Active time total", "Aktive Zeit gesamt"),
    ("idle_in_transaction_time", "idle_in_transaction_time", "Idle in transaction time total", "Leerlauf in Transaktion gesamt"),
):  # fmt: skip
    _sensor(f"pg_{_stem}_total", PG, G_POSTGRESQL, _en, _de, gauge(_PG + _fam),
            (_PG + _fam,), device_class=_DURATION, unit=_MS, state_class=_TOTAL,
            diagnostic=True)  # fmt: skip

# Redis
_R = "redis_"
for _stem, _fam, _en, _de, _on, _kw in (
    ("clients", "clients", "Clients", "Clients", True, {"state_class": _MEAS}),
    ("blocked_clients", "blocked_clients", "Blocked clients", "Blockierte Clients", False, {"state_class": _MEAS}),
    ("ops_per_second", "instantaneous_ops_per_sec", "Operations per second", "Operationen pro Sekunde", True, {"unit": "ops/s", "state_class": _MEAS}),
):  # fmt: skip
    _sensor(f"redis_{_stem}", REDIS, G_REDIS, _en, _de, gauge(_R + _fam), (_R + _fam,),
            diagnostic=not _on, **_kw)  # fmt: skip
for _stem, _fam, _en, _de, _on in (
    ("memory_used", "used_memory", "Memory used", "Speicher belegt", True),
    ("memory_rss", "used_memory_rss", "Memory RSS", "Speicher RSS", False),
    ("memory_peak", "used_memory_peak", "Memory peak", "Speicher-Spitze", False),
):
    _sensor(f"redis_{_stem}_bytes", REDIS, G_REDIS, _en, _de, gauge(_R + _fam),
            (_R + _fam,), device_class=_SIZE, unit=_BYTES,
            suggested_unit=UnitOfInformation.MEBIBYTES, state_class=_MEAS,
            precision=1, diagnostic=not _on)  # fmt: skip
_sensor("redis_maxmemory_bytes", REDIS, G_REDIS, "Memory limit", "Speicherlimit",
        Calc(_redis_maxmemory), (_R + "maxmemory",), device_class=_SIZE, unit=_BYTES,
        suggested_unit=UnitOfInformation.MEBIBYTES, state_class=_MEAS, precision=1,
        diagnostic=True)  # fmt: skip
_sensor("redis_memory_usage_pct", REDIS, G_REDIS, "Memory usage of limit",
        "Speicherauslastung des Limits", Calc(_redis_memory_pct),
        (_R + "used_memory", _R + "maxmemory"), unit=_PCT, state_class=_MEAS,
        precision=1, diagnostic=True)  # fmt: skip
_sensor("redis_fragmentation_ratio", REDIS, G_REDIS, "Memory fragmentation ratio",
        "Speicherfragmentierung", gauge(_R + "mem_fragmentation_ratio"),
        (_R + "mem_fragmentation_ratio",), state_class=_MEAS, precision=2,
        diagnostic=True)  # fmt: skip
_sensor("redis_keyspace_hitrate_pct", REDIS, G_REDIS, "Keyspace hit rate",
        "Keyspace-Trefferquote", percent(_R + "keyspace_hitrate", 100),
        (_R + "keyspace_hitrate",), unit=_PCT, state_class=_MEAS, precision=1)  # fmt: skip
_sensor("redis_uptime", REDIS, G_REDIS, "Uptime", "Laufzeit", gauge(_R + "uptime"),
        (_R + "uptime",), device_class=_DURATION, unit=_SEC, state_class=_MEAS,
        diagnostic=True)  # fmt: skip
_sensor("redis_last_save", REDIS, G_REDIS, "Last RDB save", "Letzte RDB-Sicherung",
        timestamp(_R + "rdb_last_save_time"), (_R + "rdb_last_save_time",),
        device_class=_TIMESTAMP, diagnostic=True)  # fmt: skip
for _stem, _fam, _en, _de, _unit, _on in (
    ("commands", "total_commands_processed", "Commands", "Befehle", "commands", True),
    ("connections", "total_connections_received", "Connections received", "Verbindungen empfangen", "connections", False),
    ("rejected_connections", "rejected_connections", "Connections rejected", "Verbindungen abgelehnt", "connections", False),
    ("keyspace_hits", "keyspace_hits", "Keyspace hits", "Keyspace-Treffer", "hits", False),
    ("keyspace_misses", "keyspace_misses", "Keyspace misses", "Keyspace-Fehlschläge", "misses", False),
    ("expired_keys", "expired_keys", "Expired keys", "Abgelaufene Schlüssel", "keys", False),
    ("evicted_keys", "evicted_keys", "Evicted keys", "Verdrängte Schlüssel", "keys", False),
):  # fmt: skip
    _sensor(f"redis_{_stem}_total", REDIS, G_REDIS, f"{_en} total", f"{_de} gesamt",
            gauge(_R + _fam), (_R + _fam,), unit=_unit, state_class=_TOTAL,
            diagnostic=True)  # fmt: skip
    if _on:
        _sensor(f"redis_{_stem}_rate", REDIS, G_REDIS, f"{_en} rate", f"{_de} Rate",
                rate(_R + _fam), (_R + _fam,), unit=f"{_unit}/s", state_class=_MEAS,
                precision=2)  # fmt: skip
for _stem, _fam, _en, _de in (
    ("net_input", "total_net_input_bytes", "Network input total", "Netzwerk Eingang gesamt"),
    ("net_output", "total_net_output_bytes", "Network output total", "Netzwerk Ausgang gesamt"),
):  # fmt: skip
    _sensor(f"redis_{_stem}_total", REDIS, G_REDIS, _en, _de, gauge(_R + _fam),
            (_R + _fam,), device_class=_SIZE, unit=_BYTES,
            suggested_unit=UnitOfInformation.MEBIBYTES, state_class=_TOTAL,
            precision=1, diagnostic=True)  # fmt: skip
_sensor("redis_db_keys", REDIS_DB, G_REDIS, "Keys", "Schlüssel",
        gauge(_R + "keyspace_keys", whole=True), (_R + "keyspace_keys",),
        unit="keys", state_class=_MEAS)  # fmt: skip
_sensor("redis_db_expires", REDIS_DB, G_REDIS, "Keys with expiry", "Schlüssel mit Ablauf",
        gauge(_R + "keyspace_expires", whole=True), (_R + "keyspace_expires",),
        unit="keys", state_class=_MEAS, diagnostic=True)  # fmt: skip

# nginx
_N = "nginx_"
_sensor("nginx_active_connections", NGINX, G_NGINX, "Active connections", "Aktive Verbindungen",
        gauge(_N + "active", whole=True), (_N + "active",), unit="connections",
        state_class=_MEAS)  # fmt: skip
for _stem, _fam, _en, _de in (
    ("reading", "reading", "Reading connections", "Lesende Verbindungen"),
    ("writing", "writing", "Writing connections", "Schreibende Verbindungen"),
    ("waiting", "waiting", "Waiting connections", "Wartende Verbindungen"),
):
    _sensor(f"nginx_{_stem}_connections", NGINX, G_NGINX, _en, _de,
            gauge(_N + _fam, whole=True), (_N + _fam,), unit="connections",
            state_class=_MEAS, diagnostic=True)  # fmt: skip
for _stem, _fam, _en, _de, _unit, _on in (
    ("requests", "requests", "Requests", "Anfragen", "requests", True),
    ("accepts", "accepts", "Accepted connections", "Angenommene Verbindungen", "connections", False),
    ("handled", "handled", "Handled connections", "Bearbeitete Verbindungen", "connections", False),
):  # fmt: skip
    _sensor(f"nginx_{_stem}_total", NGINX, G_NGINX, f"{_en} total", f"{_de} gesamt",
            gauge(_N + _fam), (_N + _fam,), unit=_unit, state_class=_TOTAL,
            diagnostic=not _on)  # fmt: skip
    if _on:
        _sensor(f"nginx_{_stem}_rate", NGINX, G_NGINX, f"{_en} rate", f"{_de} Rate",
                rate(_N + _fam), (_N + _fam,), unit=f"{_unit}/s", state_class=_MEAS,
                precision=2)  # fmt: skip

# HAProxy
_H = "haproxy_"
_h_gate = _gate(_H + "up", lambda i: i)
_sensor("haproxy_up", HAPROXY, G_HAPROXY, "Reachable", "Erreichbar", _flag(_H + "up"),
        (_H + "up",), platform=BINARY_SENSOR,
        device_class=BinarySensorDeviceClass.CONNECTIVITY)  # fmt: skip
_sensor("haproxy_idle_pct", HAPROXY, G_HAPROXY, "Process idle time", "Prozess-Leerlaufzeit",
        percent(_H + "process_idle_time_percent"), (_H + "process_idle_time_percent",),
        unit=_PCT, state_class=_MEAS, precision=0, gates=_h_gate)  # fmt: skip
_sensor("haproxy_version", HAPROXY, G_HAPROXY, "Version", "Version",
        _text_label(_H + "version_info"), (_H + "version_info",), diagnostic=True, gates=_h_gate)  # fmt: skip
for _stem, _fam, _en, _de in (
    ("scrapes", "exporter_scrapes_total", "Exporter scrapes total", "Exporter-Abrufe gesamt"),
    ("csv_parse_failures", "exporter_csv_parse_failures_total", "CSV parse failures total", "CSV-Parsefehler gesamt"),
):  # fmt: skip
    _sensor(f"haproxy_{_stem}_total", HAPROXY, G_HAPROXY, _en, _de,
            gauge(_H + _fam, whole=True), (_H + _fam,), unit="scrapes" if _stem == "scrapes" else "failures",
            state_class=_TOTAL, diagnostic=True)  # fmt: skip

# Rspamd
_RS = "rspamd_"
_rs_gate = _gate(_RS + "up")
_sensor("rspamd_up", HOST, G_RSPAMD, "Rspamd running", "Rspamd läuft", _flag(_RS + "up", True),
        (_RS + "up",), platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.RUNNING)  # fmt: skip
_sensor("rspamd_version", HOST, G_RSPAMD, "Rspamd version", "Rspamd-Version",
        Calc(lambda c: _text_label(_RS + "build_info")(_Host(c))), (_RS + "build_info",),
        diagnostic=True, gates=_rs_gate)  # fmt: skip
_sensor("rspamd_uptime", HOST, G_RSPAMD, "Rspamd uptime", "Rspamd-Laufzeit",
        Calc(lambda c: non_negative(c.host(_RS + "uptime"))), (_RS + "uptime",),
        device_class=_DURATION, unit=_SEC, state_class=_MEAS, diagnostic=True, gates=_rs_gate)  # fmt: skip
for _stem, _fam, _en, _de, _unit, _on in (
    ("scanned", "scanned", "Rspamd scanned messages total", "Rspamd gescannte Nachrichten gesamt", "messages", True),
    ("spam", "spam_count", "Rspamd spam messages total", "Rspamd Spam-Nachrichten gesamt", "messages", True),
    ("ham", "ham_count", "Rspamd ham messages total", "Rspamd Ham-Nachrichten gesamt", "messages", True),
    ("learned", "learned", "Rspamd learned messages total", "Rspamd gelernte Nachrichten gesamt", "messages", False),
    ("total_learns", "total_learns", "Rspamd learn operations total", "Rspamd Lernvorgänge gesamt", "operations", False),
    ("bayes_ham_learned", "bayes_ham_learned", "Rspamd Bayes ham learned total", "Rspamd Bayes Ham gelernt gesamt", "messages", False),
    ("bayes_spam_learned", "bayes_spam_learned", "Rspamd Bayes spam learned total", "Rspamd Bayes Spam gelernt gesamt", "messages", False),
):  # fmt: skip
    _sensor(f"rspamd_{_stem}_total", HOST, G_RSPAMD, _en, _de,
            Calc(lambda c, f=_RS + _fam: _whole(non_negative(c.host(f)))), (_RS + _fam,),
            unit=_unit, state_class=_TOTAL, diagnostic=not _on, gates=_rs_gate)  # fmt: skip
for _stem, _fam, _en, _de in (
    ("spam_pct", "spam_pct", "Rspamd spam share", "Rspamd Spam-Anteil"),
    ("ham_pct", "ham_pct", "Rspamd ham share", "Rspamd Ham-Anteil"),
):
    _sensor(f"rspamd_{_stem}", HOST, G_RSPAMD, _en, _de,
            Calc(lambda c, f=_RS + _fam: _pct(c.host(f))), (_RS + _fam,), unit=_PCT,
            state_class=_MEAS, precision=1, diagnostic=True, gates=_rs_gate)  # fmt: skip
for _stem, _fam, _en, _de, _on in (
    ("avg", "scan_time_avg_ms", "average", "Durchschnitt", True),
    ("min", "scan_time_min_ms", "minimum", "Minimum", False),
    ("max", "scan_time_max_ms", "maximum", "Maximum", False),
):
    _sensor(f"rspamd_scan_time_{_stem}", HOST, G_RSPAMD, f"Rspamd scan time ({_en})",
            f"Rspamd Scanzeit ({_de})",
            Calc(lambda c, f=_RS + _fam: non_negative(c.host(f))), (_RS + _fam,),
            device_class=_DURATION, unit=_MS, state_class=_MEAS, precision=1,
            diagnostic=not _on, gates=_rs_gate)  # fmt: skip
_sensor("rspamd_scan_time_samples", HOST, G_RSPAMD, "Rspamd scan time samples",
        "Rspamd Scanzeit-Stichproben",
        Calc(lambda c: _whole(non_negative(c.host(_RS + "scan_time_samples")))),
        (_RS + "scan_time_samples",), state_class=_MEAS, diagnostic=True, gates=_rs_gate)  # fmt: skip
_sensor("rspamd_bytes_allocated", HOST, G_RSPAMD, "Rspamd memory allocated",
        "Rspamd Speicher belegt",
        Calc(lambda c: non_negative(c.host(_RS + "bytes_allocated"))),
        (_RS + "bytes_allocated",), device_class=_SIZE, unit=_BYTES,
        suggested_unit=UnitOfInformation.MEBIBYTES, state_class=_MEAS, precision=1,
        diagnostic=True, gates=_rs_gate)  # fmt: skip
_sensor("rspamd_fuzzy_hashes", HOST, G_RSPAMD, "Rspamd fuzzy hashes", "Rspamd Fuzzy-Hashes",
        Calc(lambda c: _whole(non_negative(c.host(_RS + "fuzzy_hashes")))),
        (_RS + "fuzzy_hashes",), state_class=_MEAS, diagnostic=True,
        gates=_rs_gate)  # fmt: skip
_sensor("rspamd_action_total", RSPAMD_ACTION, G_RSPAMD, "Total", "Gesamt",
        Calc(lambda c: _whole(non_negative(c.value(_RS + "action_" + c.identity)))),
        any_of=("rspamd_action_",), unit="messages", state_class=_TOTAL, gates=_rs_gate)  # fmt: skip

# ClamAV
_C = "clamav_"
_c_up = _gate(_C + "up")
_c_query = _c_up + _gate(_C + "version_query_ok")
_sensor("clamav_up", HOST, G_CLAMAV, "ClamAV running", "ClamAV läuft", _flag(_C + "up", True),
        (_C + "up",), platform=BINARY_SENSOR, device_class=BinarySensorDeviceClass.RUNNING)  # fmt: skip
_sensor("clamav_version_query_ok", HOST, G_CLAMAV, "ClamAV version query",
        "ClamAV-Versionsabfrage", _flag(_C + "version_query_ok", True),
        (_C + "version_query_ok",), platform=BINARY_SENSOR, diagnostic=True, gates=_c_up)  # fmt: skip
_sensor("clamav_engine_version", HOST, G_CLAMAV, "ClamAV engine version",
        "ClamAV-Engine-Version", Calc(lambda c: _text_label(_C + "build_info")(_Host(c))),
        (_C + "build_info",), diagnostic=True, gates=_c_query)  # fmt: skip
_sensor("clamav_database_revision", HOST, G_CLAMAV, "ClamAV database revision",
        "ClamAV-Datenbank-Revision",
        Calc(lambda c: _whole(non_negative(c.host(_C + "database_version")))),
        (_C + "database_version",), diagnostic=True, gates=_c_query)  # fmt: skip
_sensor("clamav_database_updated", HOST, G_CLAMAV, "ClamAV database timestamp",
        "ClamAV-Datenbank-Zeitstempel",
        Calc(lambda c: _to_datetime(non_negative(c.host(_C + "database_timestamp")), 1.0, c.now)),
        (_C + "database_timestamp",), device_class=_TIMESTAMP, gates=_c_query)  # fmt: skip
_sensor("clamav_database_age", HOST, G_CLAMAV, "ClamAV database age", "ClamAV-Datenbank-Alter",
        Calc(lambda c: non_negative(c.host(_C + "database_age_seconds"))),
        (_C + "database_age_seconds",), device_class=_DURATION, unit=_SEC,
        suggested_unit=UnitOfTime.HOURS, state_class=_MEAS, precision=1, gates=_c_query)  # fmt: skip
_sensor("clamav_response_time", HOST, G_CLAMAV, "ClamAV response time", "ClamAV-Antwortzeit",
        Calc(lambda c: non_negative(c.host(_C + "response_time_ms"))),
        (_C + "response_time_ms",), device_class=_DURATION, unit=_MS, state_class=_MEAS,
        precision=1, gates=_c_up)  # fmt: skip

# Telegraf self-monitoring
_AG = "internal_agent_"
for _stem, _fam, _en, _de, _on in (
    ("gather_errors", "gather_errors", "gather errors", "Erfassungsfehler", True),
    ("gather_timeouts", "gather_timeouts", "gather timeouts", "Erfassungs-Timeouts", True),
    ("metrics_dropped", "metrics_dropped", "metrics dropped", "Metriken verworfen", True),
    ("metrics_rejected", "metrics_rejected", "metrics rejected", "Metriken abgelehnt", True),
    ("metrics_gathered", "metrics_gathered", "metrics gathered", "Metriken erfasst", False),
    ("metrics_written", "metrics_written", "metrics written", "Metriken geschrieben", False),
):  # fmt: skip
    _sensor(f"internal_agent_{_stem}_total", HOST, G_INTERNAL, f"Telegraf {_en} total",
            f"Telegraf {_de} gesamt",
            Calc(lambda c, f=_AG + _fam: _whole(non_negative(c.host(f)))), (_AG + _fam,),
            unit="metrics" if "metrics" in _stem else "errors", state_class=_TOTAL,
            diagnostic=True)  # fmt: skip
_G = "internal_gather_"
_sensor("internal_gather_time", PLUGIN, G_INTERNAL, "Gather time", "Erfassungsdauer",
        gauge(_G + "gather_time_ns", 1e-6), (_G + "gather_time_ns",),
        device_class=_DURATION, unit=_MS, state_class=_MEAS, precision=1, diagnostic=True)  # fmt: skip
for _stem, _fam, _en, _de, _unit, _on in (
    ("errors", "errors", "Errors total", "Fehler gesamt", "errors", True),
    ("timeouts", "gather_timeouts", "Timeouts total", "Timeouts gesamt", "timeouts", True),
    ("startup_errors", "startup_errors", "Startup errors total", "Startfehler gesamt", "errors", False),
    ("metrics_gathered", "metrics_gathered", "Metrics gathered total", "Metriken erfasst gesamt", "metrics", False),
):  # fmt: skip
    _sensor(f"internal_gather_{_stem}_total", PLUGIN, G_INTERNAL, _en, _de,
            gauge(_G + _fam, whole=True), (_G + _fam,), unit=_unit, state_class=_TOTAL,
            diagnostic=True)  # fmt: skip
_W = "internal_write_"
for _stem, _fam, _en, _de, _unit, _on in (
    ("metrics_written", "metrics_written", "Metrics written total", "Metriken geschrieben gesamt", "metrics", False),
    ("metrics_dropped", "metrics_dropped", "Metrics dropped total", "Metriken verworfen gesamt", "metrics", True),
    ("metrics_filtered", "metrics_filtered", "Metrics filtered total", "Metriken gefiltert gesamt", "metrics", False),
    ("errors", "errors", "Errors total", "Fehler gesamt", "errors", True),
):  # fmt: skip
    _sensor(f"internal_write_{_stem}_total", OUTPUT, G_INTERNAL, _en, _de,
            gauge(_W + _fam, whole=True), (_W + _fam,), unit=_unit, state_class=_TOTAL,
            diagnostic=True)  # fmt: skip
_sensor("internal_write_time", OUTPUT, G_INTERNAL, "Write time", "Schreibdauer",
        gauge(_W + "write_time_ns", 1e-6), (_W + "write_time_ns",),
        device_class=_DURATION, unit=_MS, state_class=_MEAS, precision=1, diagnostic=True)  # fmt: skip
_sensor("internal_write_buffer_size", OUTPUT, G_INTERNAL, "Buffer size", "Puffergröße",
        gauge(_W + "buffer_size", whole=True), (_W + "buffer_size",), unit="metrics",
        state_class=_MEAS, diagnostic=True)  # fmt: skip

# Maintenance (optional)
_M = "fc_maintenance_"
for _stem, _fam, _en, _de, _on in (
    ("pending", "requests_pending", "Pending requests", "Ausstehende Anfragen", True),
    ("running", "requests_running", "Running requests", "Laufende Anfragen", True),
    ("scheduled", "requests_scheduled", "Scheduled requests", "Geplante Anfragen", True),
    ("failed", "requests_error", "Failed requests", "Fehlgeschlagene Anfragen", True),
    ("completed", "requests_success", "Completed requests", "Abgeschlossene Anfragen", True),
):  # fmt: skip
    _sensor(f"maintenance_{_stem}", HOST, G_MAINTENANCE, f"Maintenance {_en.lower()}",
            f"Wartung {_de}",
            Calc(lambda c, f=_M + _fam: _whole(non_negative(c.host(f)))), (_M + _fam,),
            unit="requests", state_class=_MEAS, diagnostic=not _on)  # fmt: skip
for _stem, _fam, _en, _de in (
    ("in_maintenance_duration", "in_maintenance_duration", "Maintenance duration", "Wartungsdauer"),
    ("last_run_exec_duration", "last_run_exec_duration", "Maintenance last execution duration", "Wartung Dauer der letzten Ausführung"),
    ("last_run_prepare_duration", "last_run_prepare_duration", "Maintenance last preparation duration", "Wartung Dauer der letzten Vorbereitung"),
    ("last_run_age", "last_run_finished_seconds_ago", "Time since last maintenance run", "Zeit seit letztem Wartungslauf"),
    ("longest_in_queue", "request_longest_in_queue_duration", "Maintenance longest time in queue", "Wartung längste Wartezeit"),
    ("running_for", "request_running_for_seconds", "Maintenance request running for", "Wartung Anfrage läuft seit"),
):  # fmt: skip
    _sensor(f"maintenance_{_stem}", HOST, G_MAINTENANCE, _en, _de,
            Calc(lambda c, f=_M + _fam: non_negative(c.host(f))), (_M + _fam,),
            device_class=_DURATION, unit=_SEC, state_class=_MEAS, precision=0,
            diagnostic=True)  # fmt: skip
_sensor("maintenance_next_due", HOST, G_MAINTENANCE, "Maintenance next request due",
        "Wartung nächste Anfrage fällig",
        Calc(lambda c: _to_datetime(non_negative(c.host(_M + "request_next_due_at")), 1.0, c.now + timedelta(days=3650))),
        (_M + "request_next_due_at",), device_class=_TIMESTAMP, diagnostic=True)  # fmt: skip
_sensor("maintenance_highest_retry", HOST, G_MAINTENANCE, "Maintenance highest retry count",
        "Wartung höchste Wiederholungszahl",
        Calc(lambda c: _whole(non_negative(c.host(_M + "request_highest_retry_count")))),
        (_M + "request_highest_retry_count",), state_class=_MEAS, diagnostic=True)  # fmt: skip


def _whole(value: float | None) -> int | None:
    return int(value) if value is not None else None


class _Host:
    """Adapter exposing host-level values as ``value`` of a context."""

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

    def value(self, family: str) -> Any:
        return self._ctx.host(family)


# Families and their identities
def _label(name: str) -> Callable[[dict], str | None]:
    return lambda labels: labels.get(name) or None


def _host_identity(_labels: dict) -> str:
    return ""


def _unit_name(labels: dict) -> str | None:
    name = labels.get("name") or ""
    valid = name.isprintable() and name.endswith((".service", ".timer"))
    return name if valid else None


def _any_name(labels: dict) -> str | None:
    name = labels.get("name") or ""
    return name if name.isprintable() else None


def _both(first: str, second: str) -> Callable[[dict], str | None]:
    def identity(labels: dict) -> str | None:
        a, b = labels.get(first), labels.get(second)
        return f"{a}/{b}" if a and b else None

    return identity


def _psi(resource: str) -> Callable[[dict], str | None]:
    def identity(labels: dict) -> str | None:
        extent, period = labels.get("extent"), labels.get("period")
        return f"{resource}/{extent}/{period}" if extent and period else None

    return identity


_SECRET = re.compile(r"(?i)(password|sslpassword|passfile)\s*=\s*('[^']*'|\S+)")


def pg_identity(labels: dict) -> str | None:
    """Return a credential-free identity of a PostgreSQL database."""
    database = labels.get("datname") or labels.get("db")
    if not database:
        return None
    server = _SECRET.sub("", labels.get("server") or "")
    server = re.sub(r"//[^/@\s]*@", "//", server)
    digest = hashlib.sha1(" ".join(server.split()).encode(), usedforsecurity=False)
    return f"{digest.hexdigest()[:8]}/{database}"


def pg_server_host(labels: dict) -> str | None:
    """Return the host part of a PostgreSQL connection string without secrets."""
    match = re.search(r"(?:^|\s)host\s*=\s*(\S+)", labels.get("server") or "")
    return match[1] if match else None


def _redis_instance(labels: dict) -> str | None:
    if labels.get("socket"):
        return f"unix:{labels['socket']}"
    if labels.get("server") or labels.get("port"):
        return f"tcp:{labels.get('server', '')}:{labels.get('port', '')}"
    return None


def _redis_database(labels: dict) -> str | None:
    instance, database = _redis_instance(labels), labels.get("database")
    return f"{instance}/{database}" if instance and database else None


def _nginx(labels: dict) -> str | None:
    server = labels.get("server")
    if not server:
        return None
    return f"{server}:{labels['port']}" if labels.get("port") else server


def sanitize_url(url: str) -> str | None:
    """Return host, port and path of a URL without credentials and query."""
    if not url:
        return None
    parts = urlsplit(url)
    netloc = parts.netloc.rpartition("@")[2] or parts.path
    return f"{netloc}{parts.path}" if parts.netloc else netloc


def _haproxy(labels: dict) -> str | None:
    return sanitize_url(labels.get("url", ""))


RAW_SEPARATOR = "\x1f"


def _plugin(labels: dict) -> str | None:
    name = labels.get("input")
    if not name:
        return None
    return RAW_SEPARATOR.join((name, labels.get("alias", ""), labels.get("_id", "")))


def _output(labels: dict) -> str | None:
    name = labels.get("output")
    if not name:
        return None
    return RAW_SEPARATOR.join((name, "", labels.get("_id", "")))


def resolve_plugin_identities(raw_keys: set[str]) -> dict[str, str]:
    """Return stable, collision-free identities for plugin instances.

    The identity of an instance never depends on which other instances exist:
    an explicit alias is the identity, an unaliased plugin uses ``name/_id``
    (short id). Only duplicated aliases (a misconfiguration) are extended by
    the short id, and identical ids get a running number. Human readable names
    are derived separately by ``display_name``.
    """
    entries = {key: key.split(RAW_SEPARATOR) for key in raw_keys}
    candidates = {
        key: alias or (f"{name}/{_id[:8]}" if _id else name)
        for key, (name, alias, _id) in entries.items()
    }
    counts: dict[str, int] = {}
    for key, candidate in candidates.items():
        if entries[key][1]:
            counts[candidate] = counts.get(candidate, 0) + 1
    result = {}
    for key, candidate in candidates.items():
        if counts.get(candidate, 0) > 1:
            candidate = f"{candidate}/{entries[key][2][:8] or 'unknown'}"
        result[key] = candidate
    # Remaining collisions (identical ids) get a running number
    seen: dict[str, int] = {}
    for key in sorted(result):
        seen[result[key]] = seen.get(result[key], 0) + 1
        if seen[result[key]] > 1:
            result[key] = f"{result[key]}/{seen[result[key]]}"
    return result


@dataclass(frozen=True)
class FamilyDef:
    """Scope and identity of a metric family."""

    scope: str
    identity: Callable[[dict], str | None]


def _families(scope: str, identity: Callable, *names: str) -> dict[str, FamilyDef]:
    return dict.fromkeys(names, FamilyDef(scope, identity))


def _prefixed(prefix: str, *suffixes: str) -> tuple[str, ...]:
    return tuple(prefix + suffix for suffix in suffixes)


FAMILIES: dict[str, FamilyDef] = {}
FAMILIES.update(_families(HOST, _host_identity,
    "cpu_usage_user", "cpu_usage_system", "cpu_usage_nice", "cpu_usage_idle",
    "cpu_usage_iowait", "cpu_usage_steal", "system_n_cpus", "system_uptime",
    "mem_available", "mem_free", "mem_cached", "mem_buffered", "mem_total",
    "swap_total", "swap_in", "swap_out",
    "conntrack_ip_conntrack_count", "conntrack_ip_conntrack_max",
    "conntrack_nf_conntrack_count", "conntrack_nf_conntrack_max",
    "rspamd_up", "rspamd_build_info", "rspamd_uptime", "rspamd_scanned",
    "rspamd_spam_count", "rspamd_ham_count", "rspamd_spam_pct", "rspamd_ham_pct",
    "rspamd_scan_time_avg_ms", "rspamd_scan_time_min_ms", "rspamd_scan_time_max_ms",
    "rspamd_scan_time_samples", "rspamd_learned", "rspamd_total_learns",
    "rspamd_bayes_ham_learned", "rspamd_bayes_spam_learned", "rspamd_bytes_allocated",
    "rspamd_fuzzy_hashes",
    *_prefixed("clamav_", "up", "version_query_ok", "build_info", "database_age_seconds",
               "database_timestamp", "database_version", "response_time_ms"),
    *_prefixed("internal_agent_", "gather_errors", "gather_timeouts", "metrics_dropped",
               "metrics_gathered", "metrics_rejected", "metrics_written"),
    *_prefixed("fc_maintenance_", "requests_pending", "requests_running",
               "requests_scheduled", "requests_error", "requests_success",
               "in_maintenance_duration", "last_run_exec_duration",
               "last_run_prepare_duration", "last_run_finished_seconds_ago",
               "request_longest_in_queue_duration", "request_running_for_seconds",
               "request_next_due_at", "request_highest_retry_count"),
))  # fmt: skip
FAMILIES.update(_families(IFACE, _label("interface"),
    "net_bytes_recv", "net_bytes_sent", "net_packets_recv", "net_packets_sent",
    "net_err_in", "net_err_out", "net_drop_in", "net_drop_out"))  # fmt: skip
FAMILIES.update(_families(DISK, _label("name"), *_prefixed(
    "diskio_", "read_bytes", "write_bytes", "reads", "writes", "read_time",
    "write_time", "io_time", "weighted_io_time", "io_await", "io_util",
    "iops_in_progress", "merged_reads", "merged_writes")))  # fmt: skip
for _resource in ("cpu", "memory", "io"):
    FAMILIES.update(_families(PSI, _psi(_resource), f"psi_{_resource}"))
FAMILIES.update(_families(UNIT, _unit_name, *_prefixed(
    "systemd_units_", "active_code", "load_code", "sub_code", "mem_current",
    "mem_peak", "mem_avail", "swap_current", "swap_peak", "restarts", "pid",
    "active_enter_timestamp_us", "status_errno")))  # fmt: skip
FAMILIES.update(_families(UNIT, _any_name, *_prefixed(
    "systemd_accounting_", "cpu_usage_ns", "tasks_current", "tasks_max",
    "io_read_bytes", "io_write_bytes", "io_read_operations", "io_write_operations",
    "ip_ingress_bytes", "ip_egress_bytes", "ip_ingress_packets", "ip_egress_packets")))  # fmt: skip
FAMILIES.update(_families(WG_IFACE, _label("interface"), *_prefixed(
    "wireguard_", "up", "peers", "peers_with_handshake", "rx_bytes", "tx_bytes")))  # fmt: skip
FAMILIES.update(_families(WG_PEER, _both("interface", "peer"), *_prefixed(
    "wireguard_peer_", "latest_handshake", "handshake_age_seconds", "has_handshake",
    "rx_bytes", "tx_bytes")))  # fmt: skip
FAMILIES.update(_families(JAIL, _label("jail"), "fail2ban_up", "fail2ban_banned_total",
                          "fail2ban_failed_total"))  # fmt: skip
FAMILIES.update(_families(QUEUE, _label("queue"), *_prefixed(
    "postfix_queue_", "length", "size", "age")))  # fmt: skip
FAMILIES.update(_families(PG, pg_identity, *_prefixed(
    "postgresql_", "numbackends", "xact_commit", "xact_rollback", "blks_hit",
    "blks_read", "tup_returned", "tup_fetched", "tup_inserted", "tup_updated",
    "tup_deleted", "conflicts", "deadlocks", "temp_bytes", "temp_files",
    "blk_read_time", "blk_write_time", "sessions", "sessions_abandoned",
    "sessions_fatal", "sessions_killed", "session_time", "active_time",
    "idle_in_transaction_time", "checksum_failures")))  # fmt: skip
FAMILIES.update(_families(REDIS, _redis_instance, *_prefixed(
    "redis_", "clients", "blocked_clients", "used_memory", "used_memory_rss",
    "used_memory_peak", "maxmemory", "mem_fragmentation_ratio",
    "instantaneous_ops_per_sec", "total_commands_processed",
    "total_connections_received", "rejected_connections", "keyspace_hits",
    "keyspace_misses", "keyspace_hitrate", "expired_keys", "evicted_keys",
    "total_net_input_bytes", "total_net_output_bytes", "uptime", "rdb_last_save_time")))  # fmt: skip
FAMILIES.update(_families(REDIS_DB, _redis_database, "redis_keyspace_keys",
                          "redis_keyspace_expires"))  # fmt: skip
FAMILIES.update(_families(NGINX, _nginx, *_prefixed(
    "nginx_", "active", "reading", "writing", "waiting", "accepts", "handled", "requests")))  # fmt: skip
FAMILIES.update(_families(HAPROXY, _haproxy, *_prefixed(
    "haproxy_", "up", "process_idle_time_percent", "exporter_scrapes_total",
    "exporter_csv_parse_failures_total", "version_info")))  # fmt: skip
FAMILIES.update(_families(PLUGIN, _plugin, *_prefixed(
    "internal_gather_", "gather_time_ns", "errors", "gather_timeouts",
    "startup_errors", "metrics_gathered")))  # fmt: skip
FAMILIES.update(_families(OUTPUT, _output, *_prefixed(
    "internal_write_", "metrics_written", "metrics_dropped", "metrics_filtered",
    "errors", "write_time_ns", "buffer_size")))  # fmt: skip
# Info metrics whose label is the value
INFO_LABELS = {
    "rspamd_build_info": "version",
    "clamav_build_info": "version",
    "haproxy_version_info": "version",
}
# Prefixes of dynamic families
RSPAMD_ACTION_PREFIX = "rspamd_action_"


def family_def(name: str) -> FamilyDef | None:
    """Return the definition of a (possibly dynamic) family."""
    if name.startswith(RSPAMD_ACTION_PREFIX) and name != RSPAMD_ACTION_PREFIX:
        return FamilyDef(
            RSPAMD_ACTION, lambda _labels, n=name: n[len(RSPAMD_ACTION_PREFIX) :]
        )
    return FAMILIES.get(name)


def canonical_family(name: str) -> str | None:
    """Return the registered name of a family or sample name, if supported."""
    if family_def(name):
        return name
    if family_def(name + "_total"):
        return name + "_total"
    # The parser appends _total to samples of families declared as counters
    stripped = name.removesuffix("_total")
    return stripped if stripped != name and family_def(stripped) else None


def display_name(scope: str, identity: str) -> str:
    """Return the value of the translation placeholder of a resource."""
    if scope == PSI:
        return identity.replace("/", " ")
    if scope == PG:
        return identity.partition("/")[2]
    if scope == REDIS_DB:
        instance, _, database = identity.rpartition("/")
        return f"{_strip_redis(instance)} {database}"
    if scope == REDIS:
        return _strip_redis(identity)
    if scope in (PLUGIN, OUTPUT):
        return identity.partition("/")[0]
    return identity


def _strip_redis(identity: str) -> str:
    return identity.removeprefix("unix:").removeprefix("tcp:")


def counter_families() -> frozenset[str]:
    """Return the families which have to be observed by the rate tracker."""
    return frozenset(
        family for spec in SPECS for family in getattr(spec.calc, "counters", ())
    )


# Entities which are enabled by default: operational health and the few values
# which are needed to notice a problem. Every other entity is a disabled
# diagnostic entity that can be enabled in the entity registry.
ENABLED_BY_DEFAULT = frozenset({
    "memory_available_bytes", "systemd_failed_units",
    "wg_peers", "wg_peer_recent_handshake",
    "fail2ban_banned_cumulative_sum", "fail2ban_failed_cumulative_sum",
    "postfix_total_length", "postfix_max_age", "pg_connections",
    "redis_clients", "redis_memory_used_bytes",
    "nginx_active_connections", "nginx_requests_rate", "haproxy_up",
    "rspamd_up", "rspamd_version", "rspamd_scanned_total", "rspamd_spam_total",
    "rspamd_ham_total", "clamav_up", "clamav_engine_version", "clamav_database_age",
    "maintenance_pending", "maintenance_running", "maintenance_failed",
})  # fmt: skip


# Entities without long-term statistics: ages, uptimes, durations, peaks, limits
# and sizes which hardly change are not useful to compile (and record) as statistics
NO_STATISTICS = frozenset({
    "unit_uptime", "wg_peer_handshake_age", "postfix_queue_age", "postfix_max_age",
    "redis_uptime", "rspamd_uptime", "clamav_database_age", "internal_write_buffer_size",
    "maintenance_in_maintenance_duration", "maintenance_last_run_exec_duration",
    "maintenance_last_run_prepare_duration", "maintenance_last_run_age",
    "maintenance_longest_in_queue", "maintenance_running_for",
    "maintenance_highest_retry", "unit_tasks_max", "redis_maxmemory_bytes",
    "conntrack_max", "swap_total_bytes", "rspamd_scan_time_samples",
    "rspamd_scan_time_min", "rspamd_scan_time_max", "redis_fragmentation_ratio",
    "unit_memory_peak_bytes", "unit_swap_peak_bytes", "disk_io_in_progress",
})  # fmt: skip


def _apply_defaults() -> None:
    unknown = (ENABLED_BY_DEFAULT | NO_STATISTICS) - {spec.key for spec in SPECS}
    if unknown:
        raise ValueError(f"Unknown specs in the defaults: {sorted(unknown)}")
    SPECS[:] = [
        replace(
            spec,
            enabled_by_default=spec.key in ENABLED_BY_DEFAULT,
            state_class=None if spec.key in NO_STATISTICS else spec.state_class,
            diagnostic=spec.diagnostic or spec.key not in ENABLED_BY_DEFAULT,
        )
        for spec in SPECS
    ]


_apply_defaults()
SPECS_BY_KEY = {spec.key: spec for spec in SPECS}
GROUP_OF_KEY = {spec.key: spec.group for spec in SPECS}
SPECS_OF_GROUP: dict[str, list[Spec]] = {}
for _spec in SPECS:
    SPECS_OF_GROUP.setdefault(_spec.group, []).append(_spec)

_GROUP_PREFIXES = (
    ("cpu_", G_HOST), ("mem_", G_HOST), ("swap_", G_HOST), ("conntrack_", G_HOST),
    ("system_", G_HOST), ("net_", G_NETWORK), ("diskio_", G_DISKIO), ("psi_", G_PSI),
    ("systemd_units_", G_SYSTEMD), ("systemd_accounting_", G_ACCOUNTING),
    ("wireguard_", G_WIREGUARD), ("fail2ban_", G_FAIL2BAN), ("postfix_", G_POSTFIX),
    ("postgresql_", G_POSTGRESQL), ("redis_", G_REDIS), ("nginx_", G_NGINX),
    ("haproxy_", G_HAPROXY), ("rspamd_", G_RSPAMD), ("clamav_", G_CLAMAV),
    ("internal_", G_INTERNAL), ("fc_maintenance_", G_MAINTENANCE),
)  # fmt: skip


def family_group(family: str) -> str | None:
    """Return the metric group a family belongs to."""
    for prefix, group in _GROUP_PREFIXES:
        if family.startswith(prefix):
            return group
    return None


def spec_available(spec: Spec, families: set[str]) -> bool:
    """Return True if the families of a resource provide all sources of a spec."""
    if any(family not in families for family in spec.requires):
        return False
    if spec.any_of:
        return any(
            family == source or (source.endswith("_") and family.startswith(source))
            for source in spec.any_of
            for family in families
        )
    return True
