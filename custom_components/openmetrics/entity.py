"""Base entity handling for OpenMetrics integration."""

from collections.abc import Callable
from typing import Any, TypeVar

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

try:
    from homeassistant.helpers.typing import Undefined
except ImportError:  # Home Assistant before 2026.12
    from homeassistant.helpers.typing import UNDEFINED as Undefined

from .const import (
    DOMAIN,
    RESOURCE_TYPE_CONTAINER,
    RESOURCE_TYPE_NODE,
)
from .metrics.data import ResourceInfoData

T = TypeVar("T", bound=Entity)


def device_info_attr(device_info: DeviceInfo, name: str) -> Any:
    """Return a DeviceInfo attribute, or None if it is unset or undefined.

    Newer Home Assistant versions expose DeviceInfo as an object with attributes
    (unset ones are UNDEFINED) and deprecate its mapping interface, which is
    very slow. Older versions use a TypedDict, i.e. a plain dict.
    """
    if isinstance(device_info, dict):
        value = device_info.get(name)
    else:
        value = getattr(device_info, name, None)
    return None if value is Undefined else value


def create_device_info(
    unique_id: str,
    resource: ResourceInfoData,
    via_device: tuple[str, str] | None = None,
) -> DeviceInfo:
    """Create a device info object for a resource."""
    # Minimal required fields (-> Generic provider)
    fields: dict[str, Any] = {
        "name": resource.name,
        "identifiers": {(DOMAIN, unique_id)},
    }
    if resource.model:
        fields["model"] = resource.model
    if resource.serial_number:
        fields["serial_number"] = resource.serial_number
    if via_device:
        fields["via_device"] = via_device
    # Set resource type related attributes
    if resource.type == RESOURCE_TYPE_CONTAINER:
        fields["sw_version"] = resource.version
        fields["entry_type"] = DeviceEntryType.SERVICE
    elif resource.type == RESOURCE_TYPE_NODE:
        if resource.software and resource.version:
            fields["sw_version"] = f"{resource.software} {resource.version}"
        else:
            fields["sw_version"] = resource.software
    return DeviceInfo(**fields)


class OpenMetricsBaseEntity(CoordinatorEntity):
    """Base class for all OpenMetrics entities."""

    _attr_has_entity_name = True
    device_info: DeviceInfo

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        device_info: DeviceInfo,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.device_info = device_info
        identifier = next(iter(device_info_attr(device_info, "identifiers") or ()))
        self._attr_unique_id = f"{identifier[1]}_{self.entity_description.key}"

    @property
    def translation_key(self) -> str | None:
        """Return the translation key to translate the entity's name and states."""
        return self.entity_description.translation_key

    @property
    def unique_id(self) -> str | None:
        """Return the unique ID."""
        return self._attr_unique_id


async def async_setup_entities[T: Entity](
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    entity_factory: Callable[
        [ResourceInfoData, str, DataUpdateCoordinator, list[str]], list[T]
    ],
) -> None:
    """Set up OpenMetrics entities based on a config entry."""
    # Get coordinator
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    host = hass.data[DOMAIN][entry.entry_id]["host"]
    metric_keys = entry.data["metrics"]

    # Create entities
    entities = []
    for resource in coordinator.resources.values():
        # Create entities for each resource
        resource_entities = entity_factory(resource, host, coordinator, metric_keys)
        entities.extend(resource_entities)

    # Add entities to hass
    async_add_entities(entities)
