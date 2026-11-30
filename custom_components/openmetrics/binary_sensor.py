"""Definition for OpenMetrics binary sensors."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .entity import async_setup_entities
from .metrics.data import ResourceInfoData
from .providers.telegraf_catalog import BINARY_SENSOR
from .telegraf_entities import TelegrafBinarySensor, create_telegraf_entities


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up OpenMetrics binary sensors based on a config entry."""
    await async_setup_entities(
        hass, entry, async_add_entities, create_resource_binary_sensors
    )


def create_resource_binary_sensors(
    resource: ResourceInfoData,
    host: str,
    coordinator: DataUpdateCoordinator,
    metric_keys: list[str],
) -> list[TelegrafBinarySensor]:
    """Create binary sensor entities for the given resource."""
    return create_telegraf_entities(
        resource, host, coordinator, metric_keys, BINARY_SENSOR
    )
