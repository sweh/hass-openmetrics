"""Engine of the extended Telegraf metrics.

The engine connects the declarative catalog (``telegraf_catalog``) with the
Telegraf provider: it discovers resources, extracts the samples of the enabled
metric groups, observes cumulative counters and evaluates the catalog specs.
Metric groups which are not enabled neither extract samples nor keep state.
"""

import logging
from collections import defaultdict
from datetime import datetime
from typing import Any

from ..lib.metrics_core import Metric
from ..lib.samples import Sample
from ..metrics import MetricFilter
from ..metrics.data import ResourceInfoData
from .telegraf_catalog import (
    ALL,
    DISK,
    GROUP_OF_KEY,
    GROUP_ORDER,
    INFO_LABELS,
    OUTPUT,
    PG,
    PLUGIN,
    REDIS,
    SPECS,
    SPECS_OF_GROUP,
    UNIT,
    Spec,
    canonical_family,
    display_name,
    family_def,
    family_group,
    is_selected,
    pg_server_host,
    resolve_plugin_identities,
    spec_available,
)
from .telegraf_rates import Observation, RateTracker, non_negative, number

_LOGGER = logging.getLogger(__name__)

HOST_LABEL = "host"
CPU_LABEL = "cpu"
HOST = "host"
# The Fail2ban status is also used to gate the legacy Fail2ban sensors
ALWAYS_EXTRACTED = frozenset({"fail2ban_up"})
UNAVAILABLE_KEY = "_unavailable"
_NO_OBSERVATION = Observation()


class ExtendedMetricFilter(MetricFilter):
    """Select the samples of the enabled families which have a host label."""

    def __init__(self, engine: "ExtendedEngine") -> None:
        """Initialize the filter."""
        super().__init__(metric_key="extended", resource_label=HOST_LABEL)
        self._engine = engine

    def matches_metric(self, metric_name: str) -> bool:
        """Return True if the family is extracted."""
        return self._engine.wants(metric_name)

    def matches_labels(self, sample: Sample) -> bool:
        """Return True for samples of a host."""
        return bool(sample.labels.get(HOST_LABEL))


class _Context:
    """Values and observations available to the calculation of a spec."""

    def __init__(self, state: "_HostState", now: datetime) -> None:
        self._state = state
        self.now = now
        self.scope = HOST
        self.identity = ""

    def value(self, family: str) -> Any:
        """Return the raw value of the family for the current resource."""
        return self._state.values.get(family, {}).get(self.identity)

    def host(self, family: str) -> Any:
        """Return the host level value of the family."""
        return self._state.values.get(family, {}).get("")

    def host_dict(self, family: str) -> dict:
        """Return the per CPU values of a family."""
        return self._state.cpus.get(family, {})

    def all_values(self, family: str) -> dict:
        """Return the values of the family of all resources of the host."""
        return self._state.values.get(family, {})

    def obs(self, family: str) -> Observation:
        """Return the observation of a counter of the current resource."""
        return self._state.observations.get(
            (self.scope, self.identity, family), _NO_OBSERVATION
        )


class _HostState:
    """Values of one host for one evaluation."""

    def __init__(self) -> None:
        self.values: dict[str, dict[str, Any]] = {}
        self.cpus: dict[str, dict[str, Any]] = {}
        self.observations: dict[tuple[str, str, str], Observation] = {}
        # scope -> identity -> families
        self.present: dict[str, dict[str, set[str]]] = defaultdict(
            lambda: defaultdict(set)
        )


class ExtendedEngine:
    """Discovery, extraction and calculation of the extended metrics."""

    def __init__(self, extracted_elsewhere: frozenset[str] = frozenset()) -> None:
        """Initialize the engine without any enabled group.

        Families in ``extracted_elsewhere`` are already extracted by the
        provider itself and are only used for discovery and calculation.
        """
        self._elsewhere = extracted_elsewhere
        self._groups: frozenset[str] = frozenset()
        self._names: frozenset[str] = frozenset()
        self._tracker = RateTracker()
        # host -> scope -> identity -> families (discovery)
        self._seen: dict[str, dict[str, dict[str, set[str]]]] = {}
        self._servers: dict[str, dict[str, str]] = {}
        # Markers to detect restarts: (host, scope, identity) -> value
        self._markers: dict[tuple[str, str, str], float] = {}
        self._uptimes: dict[str, float] = {}
        # Selected resources of the filtered scopes (None: default policy)
        self._selection: frozenset[str] | None = None
        self.filter = ExtendedMetricFilter(self)

    # Configuration
    def set_selection(self, selection: frozenset[str] | None) -> None:
        """Select the resources of the filtered scopes; others keep no state."""
        self._selection = selection

    def set_groups(self, groups: set[str] | frozenset[str]) -> None:
        """Enable metric groups. State of disabled groups is dropped."""
        groups = frozenset(group for group in groups if group in SPECS_OF_GROUP)
        if groups == self._groups:
            return
        removed = self._groups - groups
        self._groups = groups
        if removed:
            # Rate state of the remaining groups is kept
            self._tracker.keep_collections(
                {
                    _collection(family)
                    for group in groups
                    for spec in SPECS_OF_GROUP[group]
                    for family in getattr(spec.calc, "counters", ())
                }
            )
            # Restart markers of removed families are dropped by the next poll
        self._names = frozenset()

    @property
    def groups(self) -> frozenset[str]:
        """Return the enabled metric groups."""
        return self._groups

    def wants(self, name: str) -> bool:
        """Return True if samples of the family are extracted."""
        if name not in self._names:
            canonical = canonical_family(name)
            if canonical is None or canonical in self._elsewhere:
                return False
            if (
                family_group(canonical) not in self._groups
                and canonical not in ALWAYS_EXTRACTED
            ):
                return False
            self._names = self._names | {name}
        return True

    # Discovery
    def register(self, family: Metric, resources: dict) -> None:
        """Register the resources of a family (independent of enabled groups)."""
        name = canonical_family(family.name)
        definition = family_def(name) if name else None
        if definition is None:
            return
        for sample in family.samples:
            host = sample.labels.get(HOST_LABEL)
            if not host:
                continue
            identity = definition.identity(sample.labels)
            if identity is None:
                continue
            # Legacy families create their resources with their own validation
            if name not in self._elsewhere and not name.startswith("cpu_usage_"):
                resources.setdefault(host, ResourceInfoData(type="node", name=host))
            seen = self._seen.setdefault(host, {})
            seen.setdefault(definition.scope, {}).setdefault(identity, set()).add(name)
            if definition.scope == PG:
                server = pg_server_host(sample.labels)
                if server:
                    self._servers.setdefault(host, {})[identity] = server

    def finish(self, resources: dict[str, ResourceInfoData]) -> set[str]:
        """Assign the discovered resources to the hosts; return the groups found."""
        found: set[str] = set()
        for host, resource in resources.items():
            scopes = self._resolve_plugins(self._seen.get(host, {}))
            scoped: dict[str, dict[str, set[str]]] = {}
            labels: dict[str, dict[str, str]] = {}
            everything = {
                f for ids in scopes.values() for fs in ids.values() for f in fs
            }
            for scope, identities in scopes.items():
                for identity, families in identities.items():
                    # Host level specs may aggregate the resources of other scopes
                    families = families | everything if scope == HOST else families
                    keys = {
                        spec.key
                        for group in GROUP_ORDER
                        for spec in SPECS_OF_GROUP[group]
                        if spec.scope == scope
                        and spec.applies(identity)
                        and spec_available(spec, families)
                    }
                    if not keys:
                        continue
                    found.update(GROUP_OF_KEY[key] for key in keys)
                    scoped.setdefault(scope, {})[identity] = keys
                    labels.setdefault(scope, {})[identity] = display_name(
                        scope, identity
                    )
            self._disambiguate_databases(host, labels.get(PG, {}))
            for scope in (PLUGIN, OUTPUT):
                self._disambiguate_plugins(labels.get(scope, {}))
            resource.scoped_metrics = scoped or None
            resource.scoped_labels = labels or None
            if scoped:
                groups = {
                    GROUP_OF_KEY[k]
                    for ids in scoped.values()
                    for keys in ids.values()
                    for k in keys
                }
                resource.available_metrics = (
                    resource.available_metrics or set()
                ) | groups
        self._seen = {}
        self._servers = {}
        return found

    @staticmethod
    def _resolve_plugins(
        scopes: dict[str, dict[str, set[str]]],
    ) -> dict[str, dict[str, set[str]]]:
        resolved = dict(scopes)
        for scope in (PLUGIN, OUTPUT):
            if scope in scopes:
                mapping = resolve_plugin_identities(set(scopes[scope]))
                resolved[scope] = {
                    mapping[raw]: families for raw, families in scopes[scope].items()
                }
        return resolved

    @staticmethod
    def _disambiguate_plugins(labels: dict[str, str]) -> None:
        """Show the short id of instances which would have the same name."""
        names: dict[str, list[str]] = defaultdict(list)
        for identity, name in labels.items():
            names[name].append(identity)
        for name, identities in names.items():
            if len(identities) > 1:
                for identity in identities:
                    labels[identity] = (
                        f"{name} ({identity.partition('/')[2] or identity})"
                    )

    def _disambiguate_databases(self, host: str, labels: dict[str, str]) -> None:
        names: dict[str, list[str]] = defaultdict(list)
        for identity, name in labels.items():
            names[name].append(identity)
        for name, identities in names.items():
            if len(identities) > 1:
                for identity in identities:
                    server = self._servers.get(host, {}).get(identity)
                    labels[identity] = f"{name} ({server or identity.split('/')[0]})"

    # Extraction
    def metric_key(self, sample_name: str) -> str | None:
        """Return the registered family of a sample name."""
        return canonical_family(sample_name)

    def sample_value(self, metric_key: str, sample: Sample) -> dict:
        """Return the identity keyed value of a sample."""
        if metric_key in INFO_LABELS:
            return {"": sample.labels.get(INFO_LABELS[metric_key]) or ""}
        if metric_key.startswith("cpu_usage_"):
            cpu = sample.labels.get(CPU_LABEL)
            return {cpu: sample.value} if cpu else {}
        definition = family_def(metric_key)
        identity = definition.identity(sample.labels) if definition else None
        return {} if identity is None else {identity: sample.value}

    # Calculation
    def calculate(
        self, host: str, metrics: dict, now: float, moment: datetime
    ) -> dict[str, Any]:
        """Evaluate the specs of the enabled groups for a host."""
        if not self._groups:
            return {}
        state = self._collect(metrics)
        self._reset_restarted(host, state)
        self._observe(host, state, now)
        context = _Context(state, moment)
        output: dict[str, Any] = {}
        unavailable: set[str] = set()
        everything = set(state.values)
        for group in self._groups:
            for spec in SPECS_OF_GROUP[group]:
                for identity, families in state.present.get(spec.scope, {}).items():
                    if not self._selected(host, spec.scope, identity, state):
                        continue
                    if spec.scope == HOST:
                        families = families | everything
                    if not spec.applies(identity) or not spec_available(spec, families):
                        continue
                    context.scope, context.identity = spec.scope, identity
                    key = spec.key if spec.scope == HOST else f"{spec.key}_{identity}"
                    output[key] = spec.calc(context)
                    if self._gated(spec, state, identity):
                        unavailable.add(key)
        if unavailable:
            output[UNAVAILABLE_KEY] = unavailable
        return output

    def _selected(
        self, host: str, scope: str, identity: str, state: "_HostState"
    ) -> bool:
        return is_selected(
            self._selection, host, scope, identity, state.present.get(DISK, ())
        )

    def _collect(self, metrics: dict) -> _HostState:
        state = _HostState()
        plugins: dict[str, set[str]] = defaultdict(set)
        for family, value in metrics.items():
            definition = family_def(family)
            if definition is None:
                continue
            if definition.scope in (PLUGIN, OUTPUT) and isinstance(value, dict):
                plugins[definition.scope].update(value)
        mappings = {
            scope: resolve_plugin_identities(raws) for scope, raws in plugins.items()
        }
        for family, value in metrics.items():
            definition = family_def(family)
            if definition is None:
                continue
            if family.startswith("cpu_usage_") and isinstance(value, dict):
                state.cpus[family] = value
                value = {"": 0}
            elif not isinstance(value, dict):
                value = {"": value}
            mapping = mappings.get(definition.scope, {})
            values = {
                mapping.get(raw, raw): raw_value for raw, raw_value in value.items()
            }
            state.values[family] = values
            for identity in values:
                state.present[definition.scope][identity].add(family)
        return state

    def _reset_restarted(self, host: str, state: _HostState) -> None:
        """Drop baselines of restarted hosts, units and Redis instances."""
        uptime = non_negative(state.values.get("system_uptime", {}).get(""))
        if uptime is not None:
            previous = self._uptimes.get(host)
            self._uptimes[host] = uptime
            if previous is not None and uptime < previous:
                self._tracker.reset((host,))
        current: set[tuple[str, str, str]] = set()
        for family, scope, direction in (
            ("systemd_units_active_enter_timestamp_us", UNIT, 0),
            ("redis_uptime", REDIS, -1),
        ):
            for identity, raw in state.values.get(family, {}).items():
                value = non_negative(raw)
                if value is None or not self._selected(host, scope, identity, state):
                    continue
                marker = (host, scope, identity)
                current.add(marker)
                previous = self._markers.get(marker)
                self._markers[marker] = value
                restarted = previous is not None and (
                    value != previous if direction == 0 else value < previous
                )
                if restarted:
                    self._tracker.reset((host, scope, identity))
        # Markers of vanished or deselected resources are not kept
        for marker in [m for m in self._markers if m[0] == host and m not in current]:
            del self._markers[marker]

    def _observe(self, host: str, state: _HostState, now: float) -> None:
        self._tracker.begin()
        for group in self._groups:
            for spec in SPECS_OF_GROUP[group]:
                for family in getattr(spec.calc, "counters", ()):
                    for identity in state.values.get(family, {}):
                        if not self._selected(host, spec.scope, identity, state):
                            continue
                        state.observations[(spec.scope, identity, family)] = (
                            _NO_OBSERVATION
                        )
        batches: dict[tuple, dict[str, Any]] = defaultdict(dict)
        windows: dict[tuple, dict[str, Any]] = defaultdict(dict)
        for scope, identity, family in state.observations:
            group_key = (host, scope, identity, _collection(family))
            target = windows if family in WINDOWED_COUNTERS else batches
            target[group_key][family] = state.values[family][identity]
        for group_key, values in windows.items():
            for family, value in values.items():
                observation = self._tracker.observe_window(
                    group_key, {family: value}, now, WINDOWED_COUNTERS[family]
                )[family]
                state.observations[(group_key[1], group_key[2], family)] = observation
        for group_key, values in batches.items():
            linked = LINKED_COUNTERS.get(group_key[3], ())
            for family, observation in self._tracker.observe_group(
                group_key, values, now, linked
            ).items():
                state.observations[(group_key[1], group_key[2], family)] = observation
        self._tracker.end((host,))

    @staticmethod
    def _gated(spec: Spec, state: _HostState, identity: str) -> bool:
        for family, mapper in spec.gates:
            target = mapper(identity)
            values = state.values.get(family, {})
            selected = values.values() if target == ALL else [values.get(target)]
            if any(number(value) == 0 for value in selected):
                return True
        return False

    def forget(self, hosts: set[str]) -> None:
        """Drop the state of hosts which are no longer exposed."""
        for host in set(self._uptimes) - hosts:
            del self._uptimes[host]
        for marker in [m for m in self._markers if m[0] not in hosts]:
            del self._markers[marker]
        self._tracker.keep_hosts(hosts)


def _collection(family: str) -> str:
    """Return the collection a counter family belongs to."""
    if family.startswith("systemd_accounting_"):
        return "systemd_accounting"
    return family.split("_", 1)[0]


# Counters observed over a time window (family -> seconds), shared by their specs
WINDOWED_COUNTERS: dict[str, float] = {
    family: spec.calc.window
    for spec in SPECS
    for family in getattr(spec.calc, "counters", ())
    if getattr(spec.calc, "window", None)
}


# Counters combined by one calculation share their baseline (see telegraf_rates)
LINKED_COUNTERS: dict[str, tuple[tuple[str, ...], ...]] = {}
for _spec in SPECS:
    _counters = getattr(_spec.calc, "counters", ())
    if len(_counters) > 1:
        _linked = LINKED_COUNTERS.setdefault(_collection(_counters[0]), ())
        if _counters not in _linked:
            LINKED_COUNTERS[_collection(_counters[0])] = (*_linked, _counters)
