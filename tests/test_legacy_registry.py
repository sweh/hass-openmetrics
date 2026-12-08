"""Backwards compatibility: entities of existing config entries do not change.

The snapshot ``fixtures/legacy_registry.json`` was recorded with the Telegraf
provider before the extended metrics were added (set ``LEGACY_SNAPSHOT_WRITE``
to a file path to record it again). An existing config entry (legacy metrics
only, no resource selection) must keep every entity ID, unique ID, unit, class,
category, enabled state and state value.
"""

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .helpers import CONTENT_TYPE, FakeClock, get_metadata, load_fixture
from .test_integration import CLOCK, REQUEST, _entry

SNAPSHOT = Path(__file__).parent / "fixtures" / "legacy_registry.json"
FIXTURES = {"telegraf_sweh00.prom": "sweh00", "telegraf_fail2ban.prom": None}


def _legacy_metrics(text: str) -> list[str]:
    available = get_metadata(text).available_metrics
    return [metric for metric in available if not metric.startswith("telegraf_")]


async def _record(hass: HomeAssistant, name: str, resource: str | None) -> dict:
    text = load_fixture(name)
    resources = [resource] if resource else list(get_metadata(text).resources)
    entry = _entry(_legacy_metrics(text), resources)
    entry.add_to_hass(hass)
    with patch(CLOCK, FakeClock()), patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.state is ConfigEntryState.LOADED
        registry = er.async_get(hass)
        devices = dr.async_get(hass)
        result = {}
        for item in er.async_entries_for_config_entry(registry, entry.entry_id):
            state = hass.states.get(item.entity_id)
            device = devices.async_get(item.device_id)
            result[item.unique_id] = {
                "entity_id": item.entity_id,
                "unit": item.unit_of_measurement,
                "device_class": item.original_device_class,
                "category": str(item.entity_category),
                "disabled_by": str(item.disabled_by),
                "translation_key": item.translation_key,
                "state_class": (item.capabilities or {}).get("state_class"),
                "device": sorted(device.identifiers) if device else None,
                "state": state.state if state else None,
            }
    await hass.config_entries.async_unload(entry.entry_id)
    return result


@pytest.mark.parametrize(("name", "resource"), FIXTURES.items())
async def test_existing_entities_are_unchanged(
    hass: HomeAssistant, name: str, resource: str | None
) -> None:
    """Entity IDs, unique IDs, units, registry settings and states are preserved."""
    recorded = await _record(hass, name, resource)
    target = os.environ.get("LEGACY_SNAPSHOT_WRITE")
    if target:
        path = Path(target)
        data = json.loads(path.read_text()) if path.exists() else {}
        data[name] = recorded
        path.write_text(json.dumps(data, indent=1, sort_keys=True, default=list))
        return
    expected = json.loads(SNAPSHOT.read_text())[name]
    current = json.loads(json.dumps(recorded, default=list))
    assert current == expected
