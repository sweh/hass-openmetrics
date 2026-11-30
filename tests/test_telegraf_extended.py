"""Tests of the rate tracker, the catalog and the extended Telegraf engine."""

import json
import math
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from custom_components.openmetrics.metrics.processor import OpenMetricsProcessor
from custom_components.openmetrics.providers.telegraf_catalog import (
    BINARY_SENSOR,
    ENABLED_BY_DEFAULT,
    FAMILIES,
    GROUPS,
    OPT_IN_GROUPS,
    PLUGIN,
    SENSOR,
    SPECS,
    SPECS_BY_KEY,
    canonical_family,
    family_def,
    resolve_plugin_identities,
)
from custom_components.openmetrics.providers.telegraf_extended import UNAVAILABLE_KEY
from custom_components.openmetrics.providers.telegraf_rates import (
    RateTracker,
    non_negative,
    number,
)
from custom_components.openmetrics.sensor import SENSORS
from custom_components.openmetrics.telegraf_entities import (
    create_telegraf_entities,
    entity_object_id,
    selectable_resources,
)

from .helpers import (
    CONTENT_TYPE,
    get_metadata,
    load_fixture,
    poll,
    remove_samples,
    set_value,
)

COMPONENT = Path(__file__).parents[1] / "custom_components" / "openmetrics"
HOST = "sweh00"
ALL_GROUPS = list(GROUPS)
DEFAULT_GROUPS = [group for group in ALL_GROUPS if group not in OPT_IN_GROUPS]


@pytest.fixture
def extended() -> str:
    """Return the extended exposition."""
    return load_fixture("telegraf_extended.prom")


EVERYTHING = "everything"


def _selection(text: str, selection: Any) -> frozenset[str] | None:
    """Return all discovered resources, the default policy (None) or a given set."""
    if selection is EVERYTHING:
        options, _ = selectable_resources(get_metadata(text).resources.values())
        return frozenset(options)
    return selection


def _processor(
    text: str, groups: list[str], selection: Any = EVERYTHING
) -> OpenMetricsProcessor:
    processor = OpenMetricsProcessor()
    get_metadata(text, processor)
    processor.set_metrics(groups)
    processor.set_resources(_selection(text, selection))
    return processor


def _entities(
    text: str,
    groups: list[str],
    platform: str = SENSOR,
    selection: Any = EVERYTHING,
) -> list:
    resource = get_metadata(text).resources[HOST]
    coordinator = MagicMock()
    coordinator.selected_resources = _selection(text, selection)
    return create_telegraf_entities(resource, "h", coordinator, groups, platform)


# Rate tracker
def test_number_rejects_invalid_values():
    """Booleans, strings, NaN, infinity and negative counters are invalid."""
    assert number(True) is None
    assert number("1") is None
    assert number(math.nan) is None
    assert number(math.inf) is None
    assert number(0) == 0.0
    assert non_negative(-1) is None
    assert non_negative(2.0**64) is None
    assert non_negative(0) == 0.0


def test_tracker_requires_baseline_and_calculates_rate():
    """The first observation has no rate; later ones use the elapsed time."""
    tracker = RateTracker()
    group = ("h", "iface", "eth0")
    assert tracker.observe_group(group, {"rx": 100}, 0)["rx"].rate is None
    result = tracker.observe_group(group, {"rx": 300}, 20)["rx"]
    assert result.rate == pytest.approx(10)
    assert result.delta == 200


def test_tracker_counter_reset_gives_no_negative_rate():
    """A decreasing counter creates a new baseline instead of a negative rate."""
    tracker = RateTracker()
    group = ("h", "x", "a")
    tracker.observe_group(group, {"c": 1000}, 0)
    reset = tracker.observe_group(group, {"c": 5}, 10)["c"]
    assert reset.rate is None
    assert tracker.observe_group(group, {"c": 55}, 20)["c"].rate == pytest.approx(5)


def test_tracker_unchanged_counter_is_genuine_zero():
    """An unchanged counter reports zero activity instead of a held rate."""
    tracker = RateTracker()
    group = ("h", "x", "a")
    tracker.observe_group(group, {"c": 0}, 0)
    assert tracker.observe_group(group, {"c": 100}, 10)["c"].rate == pytest.approx(10)
    idle = tracker.observe_group(group, {"c": 100}, 15)["c"]
    assert idle.rate == 0
    assert idle.delta == 0


def test_tracker_never_holds_a_nonzero_rate():
    """Once a counter stops increasing, every later rate is zero."""
    tracker = RateTracker()
    group = ("h", "x", "a")
    tracker.observe_group(group, {"c": 0}, 0)
    tracker.observe_group(group, {"c": 100}, 10)
    for now in (20, 120, 720, 5000):
        assert tracker.observe_group(group, {"c": 100}, now)["c"].rate == 0
    # Activity resumes: averaged over the last interval only
    assert tracker.observe_group(group, {"c": 150}, 5010)["c"].rate == pytest.approx(5)


def test_tracker_invalid_values_are_not_zero():
    """Invalid samples reset the series and never become a zero rate."""
    tracker = RateTracker()
    group = ("h", "x", "a")
    tracker.observe_group(group, {"c": 10}, 0)
    assert tracker.observe_group(group, {"c": math.nan}, 10)["c"].rate is None
    assert tracker.observe_group(group, {"c": 20}, 20)["c"].rate is None
    assert tracker.observe_group(group, {"c": 30}, 30)["c"].rate == pytest.approx(1)


LINKED = (("time", "ops"),)


def _linked(tracker, now, **values):
    return tracker.observe_group(("h", "disk", "vda", "diskio"), values, now, LINKED)


def test_tracker_linked_counters_rebaseline_together_after_partial_reset():
    """A reset of one member gives no value for any member of the pair."""
    tracker = RateTracker()
    _linked(tracker, 0, time=1000, ops=100, other=0)
    ok = _linked(tracker, 10, time=1100, ops=200, other=10)
    assert ok["time"].delta == 100 and ok["ops"].delta == 100
    partial = _linked(tracker, 20, time=5, ops=300, other=20)
    assert partial["time"].delta is None and partial["ops"].delta is None
    # Counters which are not linked keep their rate
    assert partial["other"].rate == pytest.approx(1)
    recovered = _linked(tracker, 30, time=55, ops=350, other=30)
    assert recovered["time"].delta == 50 and recovered["ops"].delta == 50


def test_tracker_linked_counters_never_mix_intervals():
    """A member returning after a gap starts a common baseline."""
    tracker = RateTracker()
    _linked(tracker, 0, time=0, ops=0)
    _linked(tracker, 10, time=10, ops=10)
    for member in ("time", "ops"):
        invalid = {"time": 20, "ops": 20}
        invalid[member] = math.nan
        broken = _linked(tracker, 20, **invalid)
        assert broken["time"].delta is None and broken["ops"].delta is None
        back = _linked(tracker, 30, time=30, ops=30)
        assert back["time"].delta is None and back["ops"].delta is None
        again = _linked(tracker, 40, time=50, ops=40)
        assert again["time"].delta == 20 and again["ops"].delta == 10
        tracker = RateTracker()
        _linked(tracker, 0, time=0, ops=0)
        _linked(tracker, 10, time=10, ops=10)


def test_tracker_missing_linked_member_recovers():
    """A missing member gives no value and a common baseline on return."""
    tracker = RateTracker()
    tracker.begin()
    _linked(tracker, 0, time=0, ops=0)
    tracker.end(("h",))
    tracker.begin()
    missing = _linked(tracker, 10, time=10)
    assert missing["time"].delta == 10
    tracker.end(("h",))
    tracker.begin()
    back = _linked(tracker, 20, time=20, ops=20)
    assert back["time"].delta is None and back["ops"].delta is None


def test_tracker_ignores_too_short_intervals():
    """Measurements closer than the minimum interval keep the old baseline."""
    tracker = RateTracker()
    group = ("h", "x", "a")
    tracker.observe_group(group, {"c": 0}, 0)
    first = tracker.observe_group(group, {"c": 10}, 10)["c"]
    assert tracker.observe_group(group, {"c": 11}, 10.01)["c"] == first


def test_tracker_reset_and_end_isolate_resources():
    """Reset and cleanup only affect the matching prefix."""
    tracker = RateTracker()
    a, b = ("h1", "unit", "a"), ("h2", "unit", "a")
    for group in (a, b):
        tracker.observe_group(group, {"c": 0}, 0)
    tracker.reset(("h1",))
    assert tracker.observe_group(a, {"c": 10}, 10)["c"].rate is None
    assert tracker.observe_group(b, {"c": 10}, 10)["c"].rate == pytest.approx(1)
    tracker.begin()
    tracker.observe_group(a, {"c": 20}, 20)
    tracker.end(("h1",))
    tracker.keep_hosts({"h1"})
    assert tracker.observe_group(b, {"c": 30}, 30)["c"].rate is None


# Catalog
def test_catalog_keys_are_unique_and_do_not_collide_with_legacy_keys():
    """Spec keys are unique and distinct from legacy sensor keys and names."""
    keys = [spec.key for spec in SPECS]
    assert len(keys) == len(set(keys))
    legacy = set(SENSORS)
    assert not set(keys) & legacy
    assert not set(keys) & set(GROUPS)


def test_catalog_defaults_are_declarative():
    """Only the listed keys are enabled by default; the rest is diagnostic."""
    assert {spec.key for spec in SPECS if spec.enabled_by_default} == ENABLED_BY_DEFAULT
    assert len(ENABLED_BY_DEFAULT) < len(SPECS) / 5
    for spec in SPECS:
        if not spec.enabled_by_default:
            assert spec.diagnostic


def test_catalog_state_classes_are_semantic():
    """Measurements and totals use state classes; enums and text never do."""
    for spec in SPECS:
        if spec.options or spec.platform == BINARY_SENSOR:
            assert spec.state_class is None, spec.key
        if spec.key.endswith(("_total", "_rate")) and spec.state_class is not None:
            expected = (
                "total_increasing" if spec.key.endswith("_total") else "measurement"
            )
            assert spec.state_class.value == expected, spec.key


def test_every_spec_and_group_is_translated():
    """All names, group labels and enum states exist in all translation files."""
    for name in ("strings.json", "translations/en.json", "translations/de.json"):
        data = json.loads((COMPONENT / name).read_text())
        for spec in SPECS:
            platform = "sensor" if spec.platform == SENSOR else "binary_sensor"
            entry = data["entity"][platform][spec.key]
            assert entry["name"], (name, spec.key)
            for option in spec.options or ():
                assert option in entry["state"], (name, spec.key, option)
        assert set(GROUPS) <= set(data["selector"]["metrics"]["options"])


def test_plugin_identities_prefer_aliases_and_resolve_duplicates():
    """Aliases are identities; duplicated aliases and equal ids get suffixes."""
    unique = resolve_plugin_identities({"cpu\x1f\x1f1", "exec\x1fmail\x1f2"})
    assert unique["exec\x1fmail\x1f2"] == "mail"
    assert unique["cpu\x1f\x1f1"] == "cpu/1"
    duplicated = resolve_plugin_identities({"exec\x1fa\x1f1", "exec\x1fa\x1f2"})
    assert len(set(duplicated.values())) == 2
    same = resolve_plugin_identities({"exec\x1fa\x1f1"})
    assert same["exec\x1fa\x1f1"] == "a"


def test_plugin_identities_do_not_depend_on_other_instances():
    """An unaliased plugin keeps its identity when instances appear or vanish."""
    first = "exec\x1f\x1fabc123"
    one = resolve_plugin_identities({first})[first]
    many = resolve_plugin_identities({first, "exec\x1f\x1fdef456", "cpu\x1f\x1f1"})
    assert many[first] == one
    assert resolve_plugin_identities({first, "exec\x1f\x1fdef456"})[first] == one
    assert resolve_plugin_identities({first})[first] == one
    # Aliases are stable as long as they are unique
    alias = "exec\x1fmail\x1fabc"
    assert resolve_plugin_identities({alias})[alias] == "mail"
    other = "exec\x1fweb\x1fdef"
    assert resolve_plugin_identities({alias, other, first})[alias] == "mail"


def test_plugin_display_names_are_separate_from_identities(extended):
    """Instances with the same plugin name are distinguished only by the label."""
    text = extended + (
        'internal_gather_errors{host="sweh00",input="exec",alias="",_id="aaaaaaaa11"} 0\n'
        'internal_gather_errors{host="sweh00",input="exec",alias="",_id="bbbbbbbb22"} 0\n'
    )
    labels = get_metadata(text).resources[HOST].scoped_labels[PLUGIN]
    exec_ids = [i for i in labels if i.endswith(("/aaaaaaaa", "/bbbbbbbb"))]
    assert len(exec_ids) == 2
    assert len({labels[i] for i in exec_ids}) == 2
    assert all(labels[i].startswith("exec (") for i in exec_ids)
    assert labels["exec/aaaaaaaa"] != "exec"
    # The identity of the remaining instance is unchanged
    single = text.replace(
        'internal_gather_errors{host="sweh00",input="exec",alias="",_id="bbbbbbbb22"} 0\n',
        "",
    )
    labels = get_metadata(single).resources[HOST].scoped_labels[PLUGIN]
    assert "exec/aaaaaaaa" in labels


# Discovery and defaults
def test_discovery_finds_all_resource_types(extended):
    """Every new resource type of the fixture is discovered from its labels."""
    resource = get_metadata(extended).resources[HOST]
    assert set(resource.scoped_metrics) >= {
        "host", "disk", "iface", "psi", "unit", "wg_iface", "wg_peer", "jail",
        "queue", "pg", "redis", "redis_db", "nginx", "haproxy", "rspamd_action",
        "plugin", "output",
    }  # fmt: skip
    assert set(resource.scoped_metrics["redis"]) == {
        "tcp:127.0.0.1:6379",
        "unix:/run/redis-rspamd/redis.sock",
    }
    assert len(resource.scoped_metrics["pg"]) == 3
    assert {"vda", "vdb"} <= set(resource.scoped_metrics["disk"])
    assert "vda1" in resource.scoped_metrics["disk"]


def test_postgresql_credentials_never_appear_in_entities(extended):
    """The connection string of the server label is not exposed anywhere."""
    for entity in _entities(extended, ["telegraf_postgresql"]):
        description = entity.entity_description
        text = f"{entity.unique_id} {entity.entity_id} {description.translation_placeholders}"
        assert "=" not in text
        assert "password" not in text.lower()


def test_only_discovered_groups_are_offered(extended):
    """Absent metrics offer no groups; the legacy fixture offers no new resources."""
    metadata = get_metadata(extended)
    assert set(GROUPS) <= set(metadata.available_metrics)
    minimal = get_metadata('system_uptime{host="a"} 1\nsystem_n_cpus{host="a"} 2\n')
    assert not set(GROUPS) & set(minimal.available_metrics)
    assert not _entities(load_fixture("telegraf_sweh00.prom"), ["telegraf_redis"])


def test_default_enabled_entities_are_few(extended):
    """Only a small, essential subset is enabled in the entity registry."""
    entities = _entities(extended, ALL_GROUPS) + _entities(
        extended, ALL_GROUPS, BINARY_SENSOR
    )
    enabled = [
        e for e in entities if e.entity_description.entity_registry_enabled_default
    ]
    assert len(entities) > 1000
    assert len(enabled) <= 40
    # Detailed metrics are disabled by default
    detailed = {
        "disk_read_throughput", "disk_utilisation", "psi_pressure",
        "conntrack_usage_pct", "pg_cache_hit_ratio",
        "internal_agent_gather_errors_total", "internal_agent_metrics_dropped_total",
    }  # fmt: skip
    assert not detailed & ENABLED_BY_DEFAULT
    detailed_groups = {
        "telegraf_internal", "telegraf_diskio", "telegraf_psi", "telegraf_network",
        "telegraf_systemd_accounting",
    }  # fmt: skip
    assert not any(
        SPECS_BY_KEY[e.entity_description.key].group in detailed_groups for e in enabled
    )
    # Disabled entities are diagnostic
    for entity in entities:
        description = entity.entity_description
        if not SPECS_BY_KEY[description.key].enabled_by_default:
            assert description.entity_category is not None


def test_default_selection_registers_no_units_plugins_or_partitions(extended):
    """Without an explicit selection systemd units and plugins are opt-in."""
    default = _entities(extended, ALL_GROUPS, selection=None)
    ids = {e.unique_id for e in default}
    assert not any(e.identity and "service" in e.identity for e in default)
    assert not any(
        SPECS_BY_KEY[e.entity_description.key].scope in {"unit", "plugin", "output"}
        for e in default
    )
    assert "h_sweh00_disk_read_bytes_total_vda" in ids
    assert "h_sweh00_disk_read_bytes_total_vda1" not in ids
    assert len(default) < len(_entities(extended, ALL_GROUPS)) / 4


def test_entity_ids_are_unique_stable_and_isolated_by_host(extended):
    """Unique IDs and entity IDs are deterministic and collision free."""
    first = _entities(extended, ALL_GROUPS)
    second = _entities(extended, ALL_GROUPS)
    assert [e.entity_id for e in first] == [e.entity_id for e in second]
    assert len({e.unique_id for e in first}) == len(first)
    assert len({e.entity_id for e in first}) == len(first)
    assert entity_object_id("a", "eth-0") != entity_object_id("a", "eth_0")
    assert entity_object_id("a", "eth0") == "a_eth0"
    assert entity_object_id("A.B:c", None) == "a_b_c"


# Processing
def test_group_filtering_extracts_only_enabled_groups(extended, clock):
    """Disabled groups produce no values, entities or tracker state."""
    processor = _processor(extended, ["telegraf_redis"])
    poll(processor, extended)
    data = poll(processor, extended)[HOST]
    assert any(key.startswith("redis_") for key in data)
    assert not any(
        key.startswith(("pg_", "nginx_", "disk_read", "unit_")) for key in data
    )
    assert not _entities(extended, [])
    legacy_only = _processor(extended, [])
    assert not any(
        key.startswith(("redis_", "rspamd_"))
        for key in poll(legacy_only, extended)[HOST]
    )


def test_disabling_a_group_keeps_rate_state_of_remaining_groups(extended, clock):
    """Removing a group drops only the baselines of that group."""
    processor = _processor(extended, ["telegraf_redis", "telegraf_nginx"])
    poll(processor, extended)
    engine = processor._provider._engine  # noqa: SLF001
    collections = {key[3] for key in engine._tracker._series}  # noqa: SLF001
    assert collections == {"redis", "nginx"}
    processor.set_metrics(["telegraf_redis"])
    assert engine.groups == frozenset({"telegraf_redis"})
    collections = {key[3] for key in engine._tracker._series}  # noqa: SLF001
    assert collections == {"redis"}
    processor.set_metrics([])
    assert not engine._tracker._series  # noqa: SLF001


def test_remaining_group_keeps_its_rate_after_another_group_is_removed(extended, clock):
    """The rate of an unaffected group does not restart after a group change."""
    processor = _processor(extended, ["telegraf_redis", "telegraf_nginx"])
    key = "nginx_requests_rate_localhost:81"
    poll(processor, extended)
    base = float(
        next(
            line.rsplit(" ", 1)[1]
            for line in extended.splitlines()
            if line.startswith("nginx_requests{")
        )
    )
    processor.set_metrics(["telegraf_nginx"])
    clock.now += 20
    fresh = set_value(extended, "nginx_requests", str(base + 200))
    assert poll(processor, fresh)[HOST][key] == pytest.approx(10)


def test_legacy_only_configuration_creates_no_new_entities(extended):
    """Upgraded entries only contain legacy keys and keep their entities."""
    legacy = ["cpu_usage_pct", "memory_usage_pct", "network_receive_bytes"]
    assert not _entities(extended, legacy)
    assert not _entities(extended, legacy, BINARY_SENSOR)


def test_redis_instances_are_separate_and_unlimited_memory_is_not_zero(extended, clock):
    """TCP and socket instances are kept apart; maxmemory 0 means no limit."""
    processor = _processor(extended, ["telegraf_redis"])
    data = poll(processor, extended)[HOST]
    assert data["redis_clients_tcp:127.0.0.1:6379"] == 1
    assert data["redis_clients_unix:/run/redis-rspamd/redis.sock"] == 1
    assert data["redis_maxmemory_bytes_unix:/run/redis-rspamd/redis.sock"] is None
    assert data["redis_maxmemory_bytes_tcp:127.0.0.1:6379"] > 0


def test_rates_follow_actual_elapsed_time_and_drop_to_zero_when_idle(extended, clock):
    """Nginx request rates use the monotonic time between fresh samples."""
    processor = _processor(extended, ["telegraf_nginx"])
    key = "nginx_requests_rate_localhost:81"
    assert poll(processor, extended)[HOST][key] is None
    base = float(
        next(
            line.rsplit(" ", 1)[1]
            for line in extended.splitlines()
            if line.startswith("nginx_requests{")
        )
    )
    clock.now += 20
    fresh = set_value(extended, "nginx_requests", str(base + 200))
    assert poll(processor, fresh)[HOST][key] == pytest.approx(10)
    clock.now += 10
    assert poll(processor, fresh)[HOST][key] == 0
    clock.now += 10
    # A counter reset (service restart) never yields a negative rate
    reset = set_value(extended, "nginx_requests", "3")
    assert poll(processor, reset)[HOST][key] is None


def test_up_metrics_mark_dependent_values_unavailable(extended, clock):
    """rspamd_up == 0 makes cached rspamd values unavailable."""
    processor = _processor(extended, ["telegraf_rspamd"])
    down = set_value(extended, "rspamd_up", "0")
    data = poll(processor, down)[HOST]
    assert "rspamd_scanned_total" in data["_unavailable"]
    assert "rspamd_up" not in data["_unavailable"]
    assert (
        UNAVAILABLE_KEY
        not in poll(_processor(extended, ["telegraf_rspamd"]), extended)[HOST]
    )


def test_invalid_values_do_not_become_zero(extended, clock):
    """NaN and infinite samples give unknown values instead of zero."""
    processor = _processor(extended, ["telegraf_redis"])
    bad = set_value(extended, "redis_clients", "NaN")
    value = poll(processor, bad)[HOST]["redis_clients_tcp:127.0.0.1:6379"]
    assert value is None or not value
    assert value is None


def test_systemd_states_are_translated_and_failed_units_counted(extended, clock):
    """Unit states are human readable; the host counts failed units."""
    processor = _processor(extended, ["telegraf_systemd"])
    data = poll(processor, extended)[HOST]
    assert data["unit_active_state_telegraf.service"] == "active"
    assert data["systemd_failed_units"] >= 0


def test_accounting_cpu_usage_is_not_clamped_and_survives_restarts(extended, clock):
    """CPU time deltas over elapsed time give multi-core values; resets give none."""
    processor = _processor(extended, ["telegraf_systemd_accounting"])
    key = "unit_cpu_usage_pct_telegraf.service"
    line = next(
        x
        for x in extended.splitlines()
        if x.startswith("systemd_accounting_cpu_usage_ns{")
        and 'name="telegraf.service"' in x
    )
    base = float(line.rsplit(" ", 1)[1])

    def with_cpu(value: float) -> str:
        head = line.rsplit(" ", 1)[0]
        return extended.replace(line, f"{head} {value}")

    assert poll(processor, extended)[HOST][key] is None
    clock.now += 10
    assert poll(processor, with_cpu(base + 20e9))[HOST][key] is None
    clock.now += 10
    # 20 CPU seconds in 10 wall seconds: two logical CPUs fully used
    assert poll(processor, with_cpu(base + 40e9))[HOST][key] == pytest.approx(200)
    clock.now += 10
    assert poll(processor, with_cpu(1000))[HOST][key] is None


def test_wireguard_peer_without_handshake_has_no_age(extended, clock):
    """A zero handshake timestamp is no handshake and no age of zero."""
    processor = _processor(extended, ["telegraf_wireguard"])
    quiet = set_value(extended, "wireguard_peer_latest_handshake", "0")
    quiet = set_value(quiet, "wireguard_peer_has_handshake", "0")
    data = poll(processor, quiet)[HOST]
    peer = "wg-home/6f29cafe471ad2f3"
    assert data[f"wg_peer_handshake_age_{peer}"] is None
    assert data[f"wg_peer_last_handshake_{peer}"] is None
    assert data[f"wg_peer_has_handshake_{peer}"] is False
    assert data[f"wg_peer_recent_handshake_{peer}"] is not True


def test_fail2ban_up_zero_marks_legacy_and_new_values_unavailable(extended, clock):
    """Cached jail values are unavailable when fail2ban_up is 0; absent up is fine."""
    down = set_value(extended, 'fail2ban_up{host="sweh00",jail="sshd"', "0")
    processor = _processor(down, ["telegraf_fail2ban"])
    data = poll(processor, down)[HOST]
    assert "fail2ban_banned_sshd" in data[UNAVAILABLE_KEY]
    assert "fail2ban_banned_cumulative_sshd" in data[UNAVAILABLE_KEY]
    assert "fail2ban_banned_adguardhome" not in data[UNAVAILABLE_KEY]
    # Older installations do not expose fail2ban_up at all
    old = "\n".join(x for x in extended.splitlines() if "fail2ban_up" not in x)
    assert (
        UNAVAILABLE_KEY not in poll(_processor(old, ["telegraf_fail2ban"]), old)[HOST]
    )


def test_hosts_are_isolated(extended, clock):
    """Samples of one host never leak into another host's resource."""
    other = extended.replace('host="sweh00"', 'host="other"')
    both = (
        extended
        + "\n"
        + "\n".join(line for line in other.splitlines() if not line.startswith("#"))
    )
    metadata = get_metadata(both)
    assert set(metadata.resources) == {"sweh00", "other"}
    processor = _processor(both, ["telegraf_redis"])
    data = poll(processor, both)
    assert data["sweh00"]["redis_clients_tcp:127.0.0.1:6379"] == 1
    assert data["other"]["redis_clients_tcp:127.0.0.1:6379"] == 1


# Resource selection
def _token(scope: str, identity: str) -> str:
    return f"{scope}|{HOST}|{identity}"


def test_selectable_resources_list_filtered_scopes_only(extended):
    """Units, disks, interfaces, databases and plugins can be selected."""
    options, default = selectable_resources(get_metadata(extended).resources.values())
    assert {token.split("|")[0] for token in options} == {
        "unit", "iface", "disk", "pg", "plugin", "output",
    }  # fmt: skip
    assert _token("unit", "telegraf.service") in options
    assert set(default) <= set(options)
    assert _token("disk", "vda") in default
    assert _token("disk", "vda1") not in default
    assert not any(t.startswith(("unit|", "plugin|", "output|")) for t in default)
    assert not any("=" in label for label in options.values())


def test_only_selected_resources_get_entities(extended):
    """Entities are only registered for the selected resources."""
    selection = frozenset({_token("unit", "telegraf.service"), _token("disk", "vda")})
    entities = _entities(extended, ALL_GROUPS, selection=selection)
    identities = {e.identity for e in entities}
    assert "telegraf.service" in identities
    assert not {i for i in identities if i and i.endswith(".service")} - {
        "telegraf.service"
    }
    assert "vda" in identities
    assert "vdb" not in identities
    host_only = _entities(extended, ["telegraf_systemd"], selection=frozenset())
    assert [e.entity_description.key for e in host_only] == ["systemd_failed_units"]
    # Low-cardinality scopes are never filtered
    assert any(i and i.startswith("tcp:") for i in identities)


def test_unselected_resources_keep_no_state_or_values(extended, clock):
    """Unselected resources are neither calculated nor observed by the tracker."""
    selection = frozenset({_token("unit", "telegraf.service")})
    processor = _processor(extended, ["telegraf_systemd_accounting"], selection)
    poll(processor, extended)
    data = poll(processor, extended)[HOST]
    units = {k for k in data if k.startswith("unit_cpu_usage_pct_")}
    assert units == {"unit_cpu_usage_pct_telegraf.service"}
    everything = _processor(extended, ["telegraf_systemd_accounting"])
    poll(everything, extended)
    selected = len(processor._provider._engine._tracker._series)  # noqa: SLF001
    full = len(everything._provider._engine._tracker._series)  # noqa: SLF001
    assert 0 < selected * 20 < full


def test_deselecting_a_resource_drops_its_state(extended, clock):
    """Tracker series and markers of deselected resources disappear."""
    processor = _processor(
        extended, ["telegraf_systemd", "telegraf_systemd_accounting"]
    )
    poll(processor, extended)
    engine = processor._provider._engine  # noqa: SLF001
    assert len({m[2] for m in engine._markers}) > 1  # noqa: SLF001
    processor.set_resources(frozenset({_token("unit", "telegraf.service")}))
    clock.now += 10
    poll(processor, extended)
    assert {m[2] for m in engine._markers} == {"telegraf.service"}  # noqa: SLF001
    assert {k[2] for k in engine._tracker._series} == {"telegraf.service"}  # noqa: SLF001


def test_failed_units_count_does_not_need_selected_units(extended, clock):
    """The host level failed unit count considers every discovered unit."""
    everything = _processor(extended, ["telegraf_systemd"])
    none = _processor(extended, ["telegraf_systemd"], selection=frozenset())
    selected = poll(none, extended)[HOST]
    assert (
        selected["systemd_failed_units"]
        == poll(everything, extended)[HOST]["systemd_failed_units"]
    )
    assert not any(k.startswith("unit_") for k in selected)


def test_state_classes_only_where_statistics_are_useful():
    """Ages, uptimes, enums and timestamps are not compiled as statistics."""
    for spec in SPECS:
        state_class = getattr(spec.state_class, "value", None)
        if spec.unit == "s":
            assert state_class != "measurement", spec.key
        if spec.options or getattr(spec.device_class, "value", None) == "timestamp":
            assert state_class is None, spec.key
        if spec.platform == BINARY_SENSOR:
            assert state_class is None, spec.key
        if spec.key.endswith("_total"):
            assert state_class in (None, "total_increasing"), spec.key


def _disk(text: str, time: int, ops: int) -> str:
    selector = 'diskio_read_time{host="sweh00",location="rzob",name="vda"'
    text = set_value(text, selector, str(time))
    return set_value(
        text, 'diskio_reads{host="sweh00",location="rzob",name="vda"', str(ops)
    )


def test_disk_latency_uses_only_compatible_intervals(extended, clock):
    """A reset of one disk counter never yields a latency from mixed intervals."""
    processor = _processor(extended, ["telegraf_diskio"])
    key = "disk_read_latency_vda"
    assert poll(processor, _disk(extended, 1000, 100))[HOST][key] is None
    clock.now += 10
    assert poll(processor, _disk(extended, 1200, 200))[HOST][key] == pytest.approx(2)
    clock.now += 10
    # Only the time counter is reset: neither a latency nor a negative value
    assert poll(processor, _disk(extended, 5, 300))[HOST][key] is None
    clock.now += 10
    assert poll(processor, _disk(extended, 45, 320))[HOST][key] == pytest.approx(2)
    clock.now += 10
    # Idle interval: no operations, no latency (not zero)
    assert poll(processor, _disk(extended, 45, 320))[HOST][key] is None


def test_postgresql_hit_ratio_ignores_partial_reset(extended, clock):
    """The cache hit ratio is only calculated from compatible deltas."""
    processor = _processor(extended, ["telegraf_postgresql"])
    keys = [
        k for k in poll(processor, extended)[HOST] if k.startswith("pg_cache_hit_ratio")
    ]
    assert keys
    clock.now += 10
    hit = set_value(extended, "postgresql_blks_hit", "1")
    values = poll(processor, hit)[HOST]
    assert values[next(k for k in keys if k.endswith("/club"))] is None


def test_families_declared_as_counters_are_extracted(extended, clock):
    """The parser renames counter samples to *_total; they must still be used."""
    counters = {
        line.split()[2]
        for line in extended.splitlines()
        if line.startswith("# TYPE ") and line.endswith(" counter")
    }
    supported = {name for name in counters if family_def(name)}
    assert {"diskio_reads", "diskio_read_bytes", "net_bytes_recv"} <= supported
    processor = _processor(extended, ALL_GROUPS)
    families = processor.parse_data(extended, CONTENT_TYPE)
    metrics = processor.extract_metrics(families, [])[HOST]
    extracted = {canonical_family(name) for name in metrics}
    assert supported <= extracted
    assert isinstance(metrics["diskio_reads"], dict)
    values = poll(processor, extended)[HOST]
    assert "disk_read_bytes_total_vda" in values


def test_canonical_family_handles_total_suffix_without_collisions():
    """Only the parser-added _total suffix is stripped; registered names win."""
    assert not [
        name
        for name in FAMILIES
        if name.endswith("_total") and name.removesuffix("_total") in FAMILIES
    ]
    for name in FAMILIES:
        assert canonical_family(name) == name
        if name + "_total" not in FAMILIES:
            assert canonical_family(name + "_total") == name
    # Registered names ending with _total are not normalised
    assert canonical_family("mem_total") == "mem_total"
    assert canonical_family("fail2ban_banned_total") == "fail2ban_banned_total"
    assert canonical_family("swap_total") == "swap_total"
    assert canonical_family("unknown_metric_total") is None
    assert canonical_family("total") is None


# Systemd CPU usage is a windowed rate shared by both CPU sensors
CPU_NS = (
    'systemd_accounting_cpu_usage_ns{host="sweh00",location="rzob",name="nginx.service"'
)
HOST_PCT = "unit_cpu_usage_host_pct_nginx.service"
ONE_PCT = "unit_cpu_usage_pct_nginx.service"
CPU_GROUPS = [
    ["telegraf_systemd_accounting"],
    ["telegraf_systemd", "telegraf_systemd_accounting"],
    ALL_GROUPS,
]


def _cpu_text(text: str, cpus: str | None, ns: float | None = None) -> str:
    text = (
        remove_samples(text, "system_n_cpus")
        if cpus is None
        else set_value(text, "system_n_cpus", cpus)
    )
    return text if ns is None else set_value(text, CPU_NS, repr(float(ns)))


def _cpu_series(processor, clock, text, cpus, load, seconds=420, collected=60):
    """Poll every 10 s; the counter of a steady load changes every ``collected`` s."""
    data = {}
    for _ in range(seconds // 10):
        clock.now += 10
        ns = int(clock.now // collected * collected) * load * 1e9
        data = poll(processor, _cpu_text(text, cpus, ns))[HOST]
    return data


def _lagging(value, full, collected=60):
    """Windowed averages lag the counter by up to one collection interval."""
    return full * (1 - (collected + 10) / 300) <= value <= full * 1.001


@pytest.mark.parametrize(
    ("groups", "cpus", "expected", "collected"),
    [
        (CPU_GROUPS[0], "1", 100.0, 60),
        (CPU_GROUPS[1], "4", 25.0, 60),
        (CPU_GROUPS[2], "2", 50.0, 120),
    ],
)
def test_unit_cpu_usage_is_normalised_to_the_cpu_count(
    extended, clock, groups, cpus, expected, collected
):
    """One CPU fully used is 100 % of a CPU and 100 / n % of the host."""
    processor = _processor(extended, groups)
    data = _cpu_series(processor, clock, extended, cpus, 1.0, 600, collected)
    assert _lagging(data[ONE_PCT], 100.0, collected)
    assert _lagging(data[HOST_PCT], expected, collected)


def test_unit_cpu_sensors_share_one_counter_series(extended, clock):
    """Both CPU sensors derive from the same windowed series of the unit."""
    processor = _processor(extended, ["telegraf_systemd_accounting"])
    _cpu_series(processor, clock, extended, "2", 1.0)
    tracker = processor._provider._engine._tracker  # noqa: SLF001
    keys = [
        key
        for key in tracker._series  # noqa: SLF001
        if key[2] == "nginx.service" and key[-1] == "systemd_accounting_cpu_usage_ns"
    ]
    assert len(keys) == 1


def test_unit_cpu_usage_of_idle_unit_is_zero_after_the_window(extended, clock):
    """An unchanged counter is idle only when nothing changed for a full window."""
    text = _cpu_text(extended, "2", 5e11)
    processor = _processor(text, ["telegraf_systemd_accounting"])
    assert poll(processor, text)[HOST][HOST_PCT] is None
    for _ in range(29):
        clock.now += 10
        assert poll(processor, text)[HOST][HOST_PCT] is None
    clock.now += 10
    data = poll(processor, text)[HOST]
    assert data[HOST_PCT] == 0
    assert data[ONE_PCT] == 0


def test_unit_cpu_usage_after_reset_and_restart(extended, clock):
    """Resets and unit restarts start a new history without spikes."""
    processor = _processor(
        extended, ["telegraf_systemd", "telegraf_systemd_accounting"]
    )
    data = _cpu_series(processor, clock, extended, "2", 1.0)
    assert _lagging(data[HOST_PCT], 50.0)
    # Counter reset: no value until two new changes have been seen
    clock.now += 10
    assert poll(processor, _cpu_text(extended, "2", 1e9))[HOST][HOST_PCT] is None
    data = _cpu_series(processor, clock, extended, "2", 1.0, 300)
    assert _lagging(data[HOST_PCT], 50.0)
    # The unit restarted: its history is dropped even if the counter continues
    clock.now += 10
    restarted = set_value(
        _cpu_text(extended, "2", 9e12),
        'systemd_units_active_enter_timestamp_us{host="sweh00",location="rzob",name="nginx.service"',
        "1.99e15",
    )
    assert poll(processor, restarted)[HOST][HOST_PCT] is None
    # An invalid sample is neither zero nor a baseline
    clock.now += 10
    invalid = _cpu_text(restarted, "2", float("nan"))
    assert poll(processor, invalid)[HOST][HOST_PCT] is None


def test_unit_cpu_usage_needs_a_valid_cpu_count(extended, clock):
    """Without or with an invalid CPU count only the host share is unknown."""
    processor = _processor(extended, ["telegraf_systemd_accounting"])
    data = _cpu_series(processor, clock, extended, None, 1.0)
    assert data[HOST_PCT] is None
    assert _lagging(data[ONE_PCT], 100.0)
    data = _cpu_series(processor, clock, extended, "0", 1.0, 60)
    assert data[HOST_PCT] is None
    # The count appearing later makes the value available again
    data = _cpu_series(processor, clock, extended, "2", 1.0, 60)
    assert _lagging(data[HOST_PCT], 50.0)
