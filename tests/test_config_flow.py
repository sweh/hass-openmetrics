"""Tests for the config flow with a Telegraf endpoint."""

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.const import CONF_SCAN_INTERVAL, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.openmetrics.client import CannotConnectError
from custom_components.openmetrics.const import (
    CONF_METRICS,
    CONF_RESOURCES,
    CONF_TELEGRAF_RESOURCES,
    DOMAIN,
    METRIC_LOAD_AVERAGE_1M,
    METRIC_SWAP_USAGE_PCT,
)
from custom_components.openmetrics.providers.telegraf_catalog import (
    GROUPS,
    OPT_IN_GROUPS,
)

from .helpers import CONTENT_TYPE, load_fixture

URL = "http://10.250.0.1:9128/metrics"
REQUEST = "custom_components.openmetrics.client.OpenMetricsClient._async_request_data"
SETUP = "custom_components.openmetrics.async_setup_entry"


async def _start_flow(hass: HomeAssistant, fixture: str):
    with patch(REQUEST, return_value=(load_fixture(fixture), CONTENT_TYPE)):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: URL, CONF_VERIFY_SSL: False}
        )


async def test_flow_discovers_telegraf_resources(hass: HomeAssistant) -> None:
    """The Telegraf endpoint can be configured without 'No resources selected'."""
    result = await _start_flow(hass, "telegraf_sweh00.prom")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "resources"
    options = result["data_schema"].schema[CONF_RESOURCES].config["options"]
    assert options == ["sweh00"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RESOURCES: ["sweh00"]}
    )
    assert result["step_id"] == "metrics"
    options = result["data_schema"].schema[CONF_METRICS].config["options"]
    assert METRIC_LOAD_AVERAGE_1M in options
    assert METRIC_SWAP_USAGE_PCT in options

    with patch(SETUP, return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_METRICS: options}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "10.250.0.1:9128 (Telegraf)"
    assert result["data"][CONF_RESOURCES] == ["sweh00"]
    assert result["data"][CONF_METRICS] == options
    assert result["data"][CONF_SCAN_INTERVAL] == 10


async def test_flow_lists_all_hosts(hass: HomeAssistant) -> None:
    """All hosts of a multi host endpoint can be selected."""
    result = await _start_flow(hass, "telegraf_multi_host.prom")
    options = result["data_schema"].schema[CONF_RESOURCES].config["options"]
    assert sorted(options) == ["alpha", "beta"]

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RESOURCES: []}
    )
    assert result["errors"] == {"base": "no_resources"}


async def test_flow_cannot_connect(hass: HomeAssistant) -> None:
    """Connection errors are reported."""
    with patch(REQUEST, side_effect=CannotConnectError("boom")):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_URL: URL, CONF_VERIFY_SSL: False}
        )
    assert result["errors"] == {"base": "cannot_connect"}


async def test_flow_offers_groups_and_preselects_only_non_opt_in(
    hass: HomeAssistant,
) -> None:
    """Extended groups are offered; high-cardinality groups are not preselected."""
    result = await _start_flow(hass, "telegraf_extended.prom")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RESOURCES: ["sweh00"]}
    )
    assert result["step_id"] == "metrics"
    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_METRICS)
    options = schema[CONF_METRICS].config["options"]
    assert set(GROUPS) <= set(options)
    preselected = key.description["suggested_value"]
    assert "telegraf_redis" in preselected
    assert not set(OPT_IN_GROUPS) & set(preselected)


async def test_flow_offers_resource_selection_with_default(
    hass: HomeAssistant,
) -> None:
    """The resource field lists units but suggests none of them nor partitions."""
    result = await _start_flow(hass, "telegraf_extended.prom")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_RESOURCES: ["sweh00"]}
    )
    schema = result["data_schema"].schema
    key = next(k for k in schema if k == CONF_TELEGRAF_RESOURCES)
    options = schema[CONF_TELEGRAF_RESOURCES].config["options"]
    suggested = key.description["suggested_value"]
    assert any(o["label"].startswith("systemd") for o in options)
    assert suggested
    assert not any(t.startswith(("unit|", "plugin|", "output|")) for t in suggested)
    assert set(suggested) <= {o["value"] for o in options}
