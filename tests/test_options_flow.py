"""Tests for the options flow with a Telegraf endpoint."""

from datetime import timedelta
from unittest.mock import patch

from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.openmetrics.client import CannotConnectError
from custom_components.openmetrics.const import (
    CONF_METRICS,
    CONF_RESOURCES,
    CONF_TELEGRAF_RESOURCES,
    DOMAIN,
)

from .helpers import CONTENT_TYPE, load_fixture
from .test_integration import HOST, REQUEST, _entry


async def _setup(hass: HomeAssistant, resources, metrics):
    entry = _entry(metrics, resources)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


def _unique_ids(hass: HomeAssistant) -> set[str]:
    return {e.unique_id for e in er.async_get(hass).entities.values()}


def _devices(hass: HomeAssistant) -> set[str]:
    return {d.name for d in dr.async_get(hass).devices.values()}


async def _configure(hass: HomeAssistant, entry, user_input):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def test_options_offer_discovered_resources_and_metrics(hass: HomeAssistant):
    """The form offers the discovered hosts and only the available metrics."""
    text = load_fixture("telegraf_multi_host.prom")
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        entry = await _setup(hass, ["alpha"], ["cpu_usage_pct"])
        result = await hass.config_entries.options.async_init(entry.entry_id)
    schema = result["data_schema"].schema
    options = {key: key for key in schema}
    resources = next(v for k, v in schema.items() if k == CONF_RESOURCES)
    metrics = next(v for k, v in schema.items() if k == CONF_METRICS)
    assert options
    assert sorted(resources.config["options"]) == ["alpha", "beta"]
    assert "load_average_1m" in metrics.config["options"]
    assert "load_average_5m" not in metrics.config["options"]


async def test_options_change_resources_metrics_and_interval(hass: HomeAssistant):
    """Changing resources, metrics and scan interval updates entities and entry."""
    text = load_fixture("telegraf_multi_host.prom")
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        entry = await _setup(hass, ["alpha"], ["cpu_usage_pct", "load_average_1m"])
        assert _devices(hass) == {"alpha"}
        coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
        assert coordinator.update_interval == timedelta(seconds=10)

        # Add a host, add a metric and change the interval
        result = await _configure(
            hass,
            entry,
            {
                CONF_RESOURCES: ["alpha", "beta"],
                CONF_METRICS: ["cpu_usage_pct", "load_average_1m", "swap_usage_pct"],
                CONF_SCAN_INTERVAL: 30,
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.data[CONF_RESOURCES] == ["alpha", "beta"]
        assert entry.data[CONF_SCAN_INTERVAL] == 30
        assert coordinator.update_interval == timedelta(seconds=30)
        assert _devices(hass) == {"alpha", "beta"}
        # alpha has no swap, so only beta gets the swap sensor
        assert _unique_ids(hass) == {
            f"{HOST}_alpha_cpu_usage_pct",
            f"{HOST}_alpha_load_average_1m",
            f"{HOST}_beta_cpu_usage_pct",
            f"{HOST}_beta_load_average_1m",
            f"{HOST}_beta_swap_usage_pct",
        }

        # Remove a host and metrics
        result = await _configure(
            hass,
            entry,
            {
                CONF_RESOURCES: ["beta"],
                CONF_METRICS: ["load_average_1m"],
                CONF_SCAN_INTERVAL: 5,
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.data[CONF_METRICS] == ["load_average_1m"]
        assert coordinator.update_interval == timedelta(seconds=5)
        assert _devices(hass) == {"beta"}
        assert _unique_ids(hass) == {f"{HOST}_beta_load_average_1m"}


async def test_options_validation_errors(hass: HomeAssistant):
    """Empty selections are rejected and the entry is left untouched."""
    text = load_fixture("telegraf_multi_host.prom")
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        entry = await _setup(hass, ["alpha"], ["cpu_usage_pct"])
        result = await _configure(
            hass,
            entry,
            {
                CONF_RESOURCES: [],
                CONF_METRICS: ["cpu_usage_pct"],
                CONF_SCAN_INTERVAL: 10,
            },
        )
        assert result["errors"] == {"base": "no_resources"}
        result = await _configure(
            hass,
            entry,
            {CONF_RESOURCES: ["alpha"], CONF_METRICS: [], CONF_SCAN_INTERVAL: 10},
        )
        assert result["errors"] == {"base": "no_metrics"}
    assert entry.data[CONF_RESOURCES] == ["alpha"]
    assert entry.data[CONF_METRICS] == ["cpu_usage_pct"]


async def test_options_form_reports_connection_errors(hass: HomeAssistant):
    """An unreachable endpoint is reported in the options form."""
    text = load_fixture("telegraf_multi_host.prom")
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        entry = await _setup(hass, ["alpha"], ["cpu_usage_pct"])
    with patch(REQUEST, side_effect=CannotConnectError("down")):
        result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_options_enable_and_disable_metric_groups(hass: HomeAssistant):
    """Groups can be added and removed; legacy entities are never touched."""
    text = load_fixture("telegraf_extended.prom")
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        entry = await _setup(hass, ["sweh00"], ["cpu_usage_pct"])
        legacy = f"{HOST}_sweh00_cpu_usage_pct"
        assert legacy in _unique_ids(hass)
        assert not any("redis" in unique_id for unique_id in _unique_ids(hass))

        result = await hass.config_entries.options.async_init(entry.entry_id)
        metrics = next(
            v for k, v in result["data_schema"].schema.items() if k == CONF_METRICS
        )
        assert "telegraf_redis" in metrics.config["options"]
        hass.config_entries.options.async_abort(result["flow_id"])

        await _configure(
            hass,
            entry,
            {
                CONF_RESOURCES: ["sweh00"],
                CONF_METRICS: ["cpu_usage_pct", "telegraf_redis"],
                CONF_SCAN_INTERVAL: 10,
            },
        )
        assert any("redis_clients" in unique_id for unique_id in _unique_ids(hass))
        assert legacy in _unique_ids(hass)

        await _configure(
            hass,
            entry,
            {
                CONF_RESOURCES: ["sweh00"],
                CONF_METRICS: ["cpu_usage_pct"],
                CONF_SCAN_INTERVAL: 10,
            },
        )
        assert not any("redis" in unique_id for unique_id in _unique_ids(hass))
        assert legacy in _unique_ids(hass)


def _selection_field(result):
    return next(
        (k, v)
        for k, v in result["data_schema"].schema.items()
        if k == CONF_TELEGRAF_RESOURCES
    )


async def test_options_resource_selection_adds_and_removes_entities(
    hass: HomeAssistant,
):
    """Selected units get entities, deselected ones lose them; others stay."""
    text = load_fixture("telegraf_extended.prom")
    metrics = ["cpu_usage_pct", "telegraf_systemd", "telegraf_diskio"]
    unit = "unit|sweh00|telegraf.service"
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        entry = await _setup(hass, ["sweh00"], metrics)
        legacy = f"{HOST}_sweh00_cpu_usage_pct"
        before = _unique_ids(hass)
        # Existing entries default to no units and no partitions
        assert not any("_unit_" in uid for uid in before)
        assert not any(uid.endswith("_vda1") for uid in before)
        assert any(uid.endswith("_vda") for uid in before)

        result = await hass.config_entries.options.async_init(entry.entry_id)
        key, selector = _selection_field(result)
        options = [o["value"] for o in selector.config["options"]]
        assert unit in options
        assert unit not in key.description["suggested_value"]
        hass.config_entries.options.async_abort(result["flow_id"])

        base = {
            CONF_RESOURCES: ["sweh00"],
            CONF_METRICS: metrics,
            CONF_SCAN_INTERVAL: 10,
        }
        await _configure(hass, entry, {**base, CONF_TELEGRAF_RESOURCES: [unit]})
        after = _unique_ids(hass)
        assert f"{HOST}_sweh00_unit_active_state_telegraf.service" in after
        assert not any(
            "_unit_" in uid and not uid.endswith("telegraf.service") for uid in after
        )
        assert {u for u in before if "_disk_" not in u} <= after
        assert not any("_disk_" in uid for uid in after)
        assert legacy in after
        assert entry.data[CONF_TELEGRAF_RESOURCES] == [unit]

        # An omitted field keeps the stored selection
        await _configure(hass, entry, base)
        assert entry.data[CONF_TELEGRAF_RESOURCES] == [unit]
        assert f"{HOST}_sweh00_unit_active_state_telegraf.service" in _unique_ids(hass)

        await _configure(hass, entry, {**base, CONF_TELEGRAF_RESOURCES: []})
        final = _unique_ids(hass)
        assert not any("telegraf.service" in uid for uid in final)
        assert legacy in final


def _without(text: str, needle: str) -> str:
    """Remove all samples whose line contains needle."""
    return "\n".join(line for line in text.splitlines() if needle not in line)


def _tokens(result) -> list[str]:
    _, selector = _selection_field(result)
    return [o["value"] for o in selector.config["options"]]


async def _refresh(hass: HomeAssistant, entry, text: str) -> None:
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        await coordinator.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)


def _club(hass: HomeAssistant):
    registry = er.async_get(hass)
    return next(
        e
        for e in registry.entities.values()
        if "pg_connections" in e.unique_id and e.unique_id.endswith("club")
    )


async def test_options_keep_entries_of_temporarily_missing_resources(
    hass: HomeAssistant,
):
    """A resource which disappears is marked unavailable, never removed."""
    text = load_fixture("telegraf_extended.prom")
    metrics = ["telegraf_postgresql"]
    registry = er.async_get(hass)
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        entry = await _setup(hass, ["sweh00"], metrics)
        club = _club(hass)
        registry.async_update_entity(club.entity_id, new_entity_id="sensor.my_club")
        unique_id = club.unique_id
        assert hass.states.get("sensor.my_club").state != "unavailable"

    # The database disappears from the endpoint
    gone = _without(text, 'datname="club"')
    await _refresh(hass, entry, gone)
    assert hass.states.get("sensor.my_club").state == "unavailable"

    base = {CONF_RESOURCES: ["sweh00"], CONF_METRICS: metrics, CONF_SCAN_INTERVAL: 10}
    with patch(REQUEST, return_value=(gone, CONTENT_TYPE)):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        present = _tokens(result)
        assert not any(t.endswith("/club") for t in present)
        hass.config_entries.options.async_abort(result["flow_id"])
        await _configure(hass, entry, {**base, CONF_TELEGRAF_RESOURCES: present})
    # Entry, custom entity ID and settings survive saving the options
    kept = registry.async_get("sensor.my_club")
    assert kept is not None and kept.unique_id == unique_id
    assert kept.disabled_by is None
    assert any(t.endswith("/club") for t in entry.data[CONF_TELEGRAF_RESOURCES])
    assert hass.states.get("sensor.my_club").state == "unavailable"

    # It reappears with the same entity
    await _refresh(hass, entry, text)
    assert registry.async_get("sensor.my_club").unique_id == unique_id
    assert hass.states.get("sensor.my_club").state != "unavailable"

    # Explicit deselection of an exposed resource removes it
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        result = await hass.config_entries.options.async_init(entry.entry_id)
        others = [t for t in _tokens(result) if not t.endswith("/club")]
        hass.config_entries.options.async_abort(result["flow_id"])
        await _configure(hass, entry, {**base, CONF_TELEGRAF_RESOURCES: others})
    assert registry.async_get("sensor.my_club") is None
    assert not any(u.endswith("club") for u in _unique_ids(hass))
    assert any(u.endswith("root") for u in _unique_ids(hass))


async def test_options_combine_group_host_and_resource_changes(hass: HomeAssistant):
    """Groups, hosts and resources can all change in one submission."""
    text = (
        load_fixture("telegraf_extended.prom")
        + "\n"
        + load_fixture("telegraf_multi_host.prom")
    )
    unit = "unit|sweh00|telegraf.service"
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        entry = await _setup(hass, ["sweh00"], ["cpu_usage_pct"])
        base = {CONF_SCAN_INTERVAL: 10}
        # Enable groups and select resources in one step; add a host
        await _configure(
            hass,
            entry,
            {
                **base,
                CONF_RESOURCES: ["sweh00", "alpha"],
                CONF_METRICS: ["cpu_usage_pct", "telegraf_systemd", "telegraf_redis"],
                CONF_TELEGRAF_RESOURCES: [unit],
            },
        )
        ids = _unique_ids(hass)
        coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
        assert f"{HOST}_sweh00_unit_active_state_telegraf.service" in ids
        assert any("redis_clients" in u for u in ids)
        assert f"{HOST}_alpha_cpu_usage_pct" in ids
        assert coordinator.selected_resources == frozenset({unit})
        assert entry.data[CONF_TELEGRAF_RESOURCES] == [unit]

        # Remove a group while changing the selection of another one
        other = "unit|sweh00|nginx.service"
        await _configure(
            hass,
            entry,
            {
                **base,
                CONF_RESOURCES: ["sweh00"],
                CONF_METRICS: ["cpu_usage_pct", "telegraf_systemd"],
                CONF_TELEGRAF_RESOURCES: [other],
            },
        )
        ids = _unique_ids(hass)
        assert not any("redis" in u for u in ids)
        assert not any(u.endswith("telegraf.service") for u in ids)
        assert f"{HOST}_sweh00_unit_active_state_nginx.service" in ids
        assert not any("_alpha_" in u for u in ids)
        assert coordinator.selected_resources == frozenset({other})
        assert entry.data[CONF_METRICS] == ["cpu_usage_pct", "telegraf_systemd"]


async def test_failed_options_update_leaves_consistent_state(hass: HomeAssistant):
    """A failing update restores the coordinator and keeps entry and registry."""
    text = load_fixture("telegraf_extended.prom")
    unit = "unit|sweh00|telegraf.service"
    metrics = ["cpu_usage_pct", "telegraf_systemd"]
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        entry = await _setup(hass, ["sweh00"], metrics)
        coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
        before_ids = _unique_ids(hass)
        before_data = dict(entry.data)
        user_input = {
            CONF_RESOURCES: ["sweh00"],
            CONF_METRICS: ["cpu_usage_pct"],
            CONF_SCAN_INTERVAL: 10,
            CONF_TELEGRAF_RESOURCES: [unit],
        }
        manager = hass.data[DOMAIN][entry.entry_id]["entity_manager"]
        with patch.object(manager, "update_metrics", side_effect=RuntimeError("x")):
            result = await _configure(hass, entry, user_input)
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "unknown"}
        assert dict(entry.data) == before_data
        assert coordinator.selected_resources is None
        engine = coordinator._client.processor._provider._engine  # noqa: SLF001
        assert engine.groups == frozenset({"telegraf_systemd"})
        assert not any("telegraf.service" in u for u in _unique_ids(hass))
        assert before_ids <= _unique_ids(hass)

        # An endpoint which fails when the form is submitted changes nothing
        calls = iter([(text, CONTENT_TYPE)])

        def flaky(*_args, **_kwargs):
            try:
                return next(calls)
            except StopIteration:
                raise CannotConnectError("down") from None

        with patch(REQUEST, side_effect=flaky):
            result = await _configure(hass, entry, user_input)
        assert result["type"] is FlowResultType.FORM
        assert result["errors"]
        assert dict(entry.data) == before_data
        assert coordinator.selected_resources is None
        assert not any("telegraf.service" in u for u in _unique_ids(hass))
