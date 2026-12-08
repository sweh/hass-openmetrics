"""Definition for OpenMetrics sensors."""

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.components.sensor.const import SensorDeviceClass, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfDataRate,
    UnitOfInformation,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
)

from .const import (
    DOMAIN,
    METRIC_CPU_TEMP,
    METRIC_CPU_USAGE_PCT,
    METRIC_DEVICE_NAME,
    METRIC_DISK_USAGE_BYTES,
    METRIC_DISK_USAGE_PCT,
    METRIC_FAIL2BAN_BANNED,
    METRIC_FAIL2BAN_BANNED_TOTAL,
    METRIC_FAIL2BAN_FAILED,
    METRIC_FAIL2BAN_FAILED_TOTAL,
    METRIC_LOAD_AVERAGE_1M,
    METRIC_LOAD_AVERAGE_5M,
    METRIC_LOAD_AVERAGE_15M,
    METRIC_MEMORY_USAGE_BYTES,
    METRIC_MEMORY_USAGE_PCT,
    METRIC_NETWORK_RECEIVE_BYTES,
    METRIC_NETWORK_TRANSMIT_BYTES,
    METRIC_SWAP_USAGE_BYTES,
    METRIC_SWAP_USAGE_PCT,
    METRIC_UPTIME_SECONDS,
    PROPERTY_CPU_CORES,
    PROPERTY_DEVICE_MODEL,
    PROPERTY_DEVICE_SERIAL,
    PROPERTY_DEVICE_SOFTWARE,
    PROPERTY_DISK_DEVICE,
    PROPERTY_DISK_SIZE,
    PROPERTY_LAST_START_TIME,
    PROPERTY_MEMORY_SIZE,
    PROPERTY_NETWORK_SPEED,
    PROPERTY_SWAP_SIZE,
)
from .coordinator import OpenMetricsDataUpdateCoordinator
from .entity import (
    OpenMetricsBaseEntity,
    async_setup_entities,
    create_device_info,
    device_info_attr,
)
from .metrics.data import ResourceInfoData
from .providers.node_exporter import (
    METRIC_VIRTUAL_RESOURCE_STATUS,
    METRIC_VIRTUAL_RESOURCE_UPTIME,
    METRIC_VIRTUAL_RESOURCES,
)
from .providers.telegraf_catalog import SENSOR
from .providers.telegraf_extended import UNAVAILABLE_KEY
from .telegraf_entities import create_telegraf_entities

FAIL2BAN_ICON = "mdi:shield-lock-outline"
SENSORS = {
    METRIC_MEMORY_USAGE_BYTES: SensorEntityDescription(
        key=METRIC_MEMORY_USAGE_BYTES,
        icon="mdi:memory",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.MEGABYTES,
        suggested_display_precision=2,
        translation_key=METRIC_MEMORY_USAGE_BYTES,
    ),
    METRIC_MEMORY_USAGE_PCT: SensorEntityDescription(
        key=METRIC_MEMORY_USAGE_PCT,
        icon="mdi:memory",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=2,
        translation_key=METRIC_MEMORY_USAGE_PCT,
    ),
    METRIC_SWAP_USAGE_BYTES: SensorEntityDescription(
        key=METRIC_SWAP_USAGE_BYTES,
        icon="mdi:memory",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.MEGABYTES,
        suggested_display_precision=2,
        translation_key=METRIC_SWAP_USAGE_BYTES,
    ),
    METRIC_SWAP_USAGE_PCT: SensorEntityDescription(
        key=METRIC_SWAP_USAGE_PCT,
        icon="mdi:memory",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=2,
        translation_key=METRIC_SWAP_USAGE_PCT,
    ),
    METRIC_LOAD_AVERAGE_1M: SensorEntityDescription(
        key=METRIC_LOAD_AVERAGE_1M,
        icon="mdi:gauge",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        translation_key=METRIC_LOAD_AVERAGE_1M,
    ),
    METRIC_LOAD_AVERAGE_5M: SensorEntityDescription(
        key=METRIC_LOAD_AVERAGE_5M,
        icon="mdi:gauge",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        translation_key=METRIC_LOAD_AVERAGE_5M,
    ),
    METRIC_LOAD_AVERAGE_15M: SensorEntityDescription(
        key=METRIC_LOAD_AVERAGE_15M,
        icon="mdi:gauge",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        translation_key=METRIC_LOAD_AVERAGE_15M,
    ),
    METRIC_FAIL2BAN_BANNED: SensorEntityDescription(
        key=METRIC_FAIL2BAN_BANNED,
        icon=FAIL2BAN_ICON,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key=METRIC_FAIL2BAN_BANNED,
    ),
    METRIC_FAIL2BAN_FAILED: SensorEntityDescription(
        key=METRIC_FAIL2BAN_FAILED,
        icon=FAIL2BAN_ICON,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key=METRIC_FAIL2BAN_FAILED,
    ),
    METRIC_FAIL2BAN_BANNED_TOTAL: SensorEntityDescription(
        key=METRIC_FAIL2BAN_BANNED_TOTAL,
        icon=FAIL2BAN_ICON,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key=METRIC_FAIL2BAN_BANNED_TOTAL,
    ),
    METRIC_FAIL2BAN_FAILED_TOTAL: SensorEntityDescription(
        key=METRIC_FAIL2BAN_FAILED_TOTAL,
        icon=FAIL2BAN_ICON,
        state_class=SensorStateClass.MEASUREMENT,
        translation_key=METRIC_FAIL2BAN_FAILED_TOTAL,
    ),
    METRIC_CPU_USAGE_PCT: SensorEntityDescription(
        key=METRIC_CPU_USAGE_PCT,
        icon="mdi:cpu-64-bit",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=2,
        translation_key=METRIC_CPU_USAGE_PCT,
    ),
    METRIC_CPU_TEMP: SensorEntityDescription(
        key=METRIC_CPU_TEMP,
        icon="mdi:thermometer",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=2,
        translation_key=METRIC_CPU_TEMP,
    ),
    METRIC_DISK_USAGE_BYTES: SensorEntityDescription(
        key=METRIC_DISK_USAGE_BYTES,
        icon="mdi:harddisk",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.BYTES,
        suggested_unit_of_measurement=UnitOfInformation.MEGABYTES,
        suggested_display_precision=2,
        translation_key=METRIC_DISK_USAGE_BYTES,
    ),
    METRIC_DISK_USAGE_PCT: SensorEntityDescription(
        key=METRIC_DISK_USAGE_PCT,
        icon="mdi:harddisk",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=2,
        translation_key=METRIC_DISK_USAGE_PCT,
    ),
    METRIC_NETWORK_RECEIVE_BYTES: SensorEntityDescription(
        key=METRIC_NETWORK_RECEIVE_BYTES,
        icon="mdi:download-network",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        suggested_display_precision=2,
        translation_key=METRIC_NETWORK_RECEIVE_BYTES,
    ),
    METRIC_NETWORK_TRANSMIT_BYTES: SensorEntityDescription(
        key=METRIC_NETWORK_TRANSMIT_BYTES,
        icon="mdi:upload-network",
        device_class=SensorDeviceClass.DATA_RATE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfDataRate.BYTES_PER_SECOND,
        suggested_unit_of_measurement=UnitOfDataRate.KILOBYTES_PER_SECOND,
        suggested_display_precision=2,
        translation_key=METRIC_NETWORK_TRANSMIT_BYTES,
    ),
    METRIC_UPTIME_SECONDS: SensorEntityDescription(
        key=METRIC_UPTIME_SECONDS,
        icon="mdi:clock-outline",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.DAYS,
        suggested_display_precision=0,
        translation_key=METRIC_UPTIME_SECONDS,
    ),
    METRIC_DEVICE_NAME: SensorEntityDescription(
        key=METRIC_DEVICE_NAME,
        icon="mdi:information",
        translation_key=METRIC_DEVICE_NAME,
        entity_registry_visible_default=False,
    ),
    METRIC_VIRTUAL_RESOURCES: SensorEntityDescription(
        key=METRIC_VIRTUAL_RESOURCES,
        icon="mdi:docker",
        translation_key=METRIC_VIRTUAL_RESOURCES,
    ),
}
VIRTUAL_SENSORS = {
    METRIC_VIRTUAL_RESOURCE_STATUS: SensorEntityDescription(
        key=METRIC_VIRTUAL_RESOURCE_STATUS,
        icon="mdi:docker",
        translation_key=METRIC_VIRTUAL_RESOURCE_STATUS,
    ),
    METRIC_VIRTUAL_RESOURCE_UPTIME: SensorEntityDescription(
        key=METRIC_VIRTUAL_RESOURCE_UPTIME,
        icon="mdi:clock-outline",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTime.SECONDS,
        suggested_unit_of_measurement=UnitOfTime.DAYS,
        suggested_display_precision=0,
        translation_key=METRIC_VIRTUAL_RESOURCE_UPTIME,
    ),
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up OpenMetrics sensors based on a config entry."""
    await async_setup_entities(hass, entry, async_add_entities, create_resource_sensors)


def create_resource_sensors(
    resource: ResourceInfoData,
    host: str,
    coordinator: DataUpdateCoordinator,
    metric_keys: list[str],
) -> list[Any]:
    """Create sensor entities for the given resource."""
    sensors = []
    unique_id = f"{host}_{resource.name}"
    if resource.is_virtual:
        via_device = (DOMAIN, f"{host}_{resource.via_resource}")
        device_info = create_device_info(unique_id, resource, via_device)
        sensor_descriptions = VIRTUAL_SENSORS
    else:
        device_info = create_device_info(unique_id, resource)
        sensor_descriptions = SENSORS
    # Create sensors
    for key, description in sensor_descriptions.items():
        # Skip metrics which are not available for this resource
        if (
            resource.available_metrics is not None
            and key not in resource.available_metrics
        ):
            continue
        # Check if metric is selected/enabled
        if key in metric_keys:
            # Create network interface sensors
            if (
                key in (METRIC_NETWORK_RECEIVE_BYTES, METRIC_NETWORK_TRANSMIT_BYTES)
                and resource.network_interfaces
            ):
                for interface in sorted(resource.network_interfaces):
                    # Skip interfaces which do not provide this metric
                    if not _is_available(resource.interface_metrics, interface, key):
                        continue
                    # Recreate description with interface as translation placeholder
                    desc = create_modified_sensor_description(
                        description, translation_placeholders={"interface": interface}
                    )
                    # Create sensor with modified description and identity
                    sensor = OpenMetricsSensor(
                        coordinator, desc, device_info, interface
                    )
                    sensors.append(sensor)
            elif (
                key in (METRIC_FAIL2BAN_BANNED, METRIC_FAIL2BAN_FAILED)
                and resource.jails
            ):
                for jail in sorted(resource.jails):
                    # Skip jails which do not provide this metric
                    if not _is_available(resource.jail_metrics, jail, key):
                        continue
                    desc = create_modified_sensor_description(
                        description, translation_placeholders={"jail": jail}
                    )
                    sensors.append(
                        OpenMetricsSensor(coordinator, desc, device_info, jail)
                    )
            elif (
                key in (METRIC_DISK_USAGE_BYTES, METRIC_DISK_USAGE_PCT)
                and resource.filesystems
            ):
                for filesystem, unit in resource.filesystems.items():
                    # Skip filesystems which do not provide this metric
                    if not _is_available(resource.filesystem_metrics, filesystem, key):
                        continue
                    changes = {"translation_placeholders": {"filesystem": filesystem}}
                    # For disk usage bytes, suggest the appropriate unit
                    if key == METRIC_DISK_USAGE_BYTES:
                        changes["suggested_unit_of_measurement"] = unit
                    # Recreate description with defined changes
                    desc = create_modified_sensor_description(description, changes)

                    # Create sensor with modified description and identity
                    sensor = OpenMetricsSensor(
                        coordinator, desc, device_info, filesystem
                    )
                    sensors.append(sensor)
            # Create other sensors
            else:
                sensor = OpenMetricsSensor(coordinator, description, device_info)
                sensors.append(sensor)
    sensors.extend(
        create_telegraf_entities(resource, host, coordinator, metric_keys, SENSOR)
    )
    return sensors


def _is_available(
    available: dict[str, set[str]] | None, identity: str, key: str
) -> bool:
    """Check if a metric is available for an interface, filesystem or jail."""
    return available is None or key in available.get(identity, set())


def create_modified_sensor_description(
    description: SensorEntityDescription,
    changes: dict[str, Any] | None = None,
    **kwargs: Any,
) -> SensorEntityDescription:
    """Create a new SensorEntityDescription with modified attributes.

    This function allows overwriting any SensorEntityDescription property.
    Can accept changes either as a dict or as keyword arguments.
    For translation_placeholders, pass a dict that will be merged with existing ones.
    To replace translation_placeholders entirely, use a special key '_replace_placeholders'.
    """
    # Merge dict changes with keyword arguments (kwargs take precedence)
    if changes is None:
        changes = {}
    else:
        changes = changes.copy()  # Avoid modifying the original dict
    changes.update(kwargs)

    # Handle translation placeholders merging
    translation_placeholders = {}
    if description.translation_placeholders:
        translation_placeholders.update(description.translation_placeholders)

    # Check if we should replace placeholders entirely
    if "_replace_placeholders" in changes:
        translation_placeholders = changes.pop("_replace_placeholders") or {}
    elif "translation_placeholders" in changes:
        # Merge with existing placeholders
        if changes["translation_placeholders"]:
            translation_placeholders.update(changes["translation_placeholders"])
        changes.pop("translation_placeholders")

    return SensorEntityDescription(
        key=changes.get("key", description.key),
        icon=changes.get("icon", description.icon),
        device_class=changes.get("device_class", description.device_class),
        state_class=changes.get("state_class", description.state_class),
        native_unit_of_measurement=changes.get(
            "native_unit_of_measurement", description.native_unit_of_measurement
        ),
        suggested_unit_of_measurement=changes.get(
            "suggested_unit_of_measurement", description.suggested_unit_of_measurement
        ),
        suggested_display_precision=changes.get(
            "suggested_display_precision", description.suggested_display_precision
        ),
        translation_key=changes.get("translation_key", description.translation_key),
        translation_placeholders=translation_placeholders
        if translation_placeholders
        else None,
    )


class OpenMetricsSensor(OpenMetricsBaseEntity, SensorEntity):
    """Representation of an OpenMetrics sensor."""

    _attr_has_entity_name = True
    entity_description: SensorEntityDescription
    device_info: DeviceInfo

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        description: SensorEntityDescription,
        device_info: DeviceInfo,
        identity: str | None = None,
    ) -> None:
        """Initialize the sensor."""
        self.entity_description = description
        self.identity = identity
        super().__init__(coordinator, device_info)

        if self._attr_unique_id and identity:
            # Add identity to the unique ID if provided
            self._attr_unique_id += f"_{identity}"

        if self._attr_unique_id:
            # Replace invalid characters in the unique ID with underscores
            self.entity_id = f"sensor.{self._attr_unique_id.replace('.', '_').replace(':', '_').replace('/', '_')}"

    @property
    def available(self) -> bool:
        """Return False if the source of the value is known not to be collected."""
        if not super().available:
            return False
        resource = device_info_attr(self.device_info, "name")
        if not resource or not self.coordinator.data:
            return True
        key = self.entity_description.key
        if self.identity:
            key += "_" + self.identity
        return key not in self.coordinator.data.get(resource, {}).get(
            UNAVAILABLE_KEY, ()
        )

    @property
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        if not self.coordinator.data:
            return None
        resource = device_info_attr(self.device_info, "name")
        if not resource:
            return None
        if METRIC_DEVICE_NAME in self.entity_description.key:
            return resource
        if self.identity:
            return self.coordinator.data.get(resource, {}).get(
                self.entity_description.key + "_" + self.identity
            )
        return self.coordinator.data.get(resource, {}).get(self.entity_description.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return the state attributes."""
        # Set resource related attributes
        if isinstance(self.coordinator, OpenMetricsDataUpdateCoordinator):
            # Set device info attributes
            if self.entity_description.key == METRIC_DEVICE_NAME:
                properties = {}
                # Model
                properties[PROPERTY_DEVICE_MODEL] = (
                    device_info_attr(self.device_info, "model") or "n/a"
                )
                # Software
                if (
                    device_info_attr(self.device_info, "entry_type")
                    == DeviceEntryType.SERVICE
                ):
                    software = device_info_attr(self.device_info, "name")
                    if software and device_info_attr(self.device_info, "sw_version"):
                        software += (
                            f" {device_info_attr(self.device_info, 'sw_version')}"
                        )
                else:
                    software = device_info_attr(self.device_info, "sw_version")
                properties[PROPERTY_DEVICE_SOFTWARE] = software or "n/a"
                # Serial number
                properties[PROPERTY_DEVICE_SERIAL] = (
                    device_info_attr(self.device_info, "serial_number") or "n/a"
                )
                # Return the properties
                return properties

            # Get the resource data
            resource = device_info_attr(self.device_info, "name")
            if resource and self.coordinator.data:
                resource_data = self.coordinator.data.get(resource, {})
                if not resource_data:
                    return None
            else:
                return None

            # Set the last start time attribute
            if self.entity_description.key in (
                METRIC_UPTIME_SECONDS,
                METRIC_VIRTUAL_RESOURCE_UPTIME,
            ):
                return {
                    PROPERTY_LAST_START_TIME: resource_data.get(
                        PROPERTY_LAST_START_TIME
                    )
                }
            # Set the CPU cores attribute
            if self.entity_description.key == METRIC_CPU_USAGE_PCT:
                return {PROPERTY_CPU_CORES: resource_data.get(PROPERTY_CPU_CORES)}
            # Set the memory size attribute
            if self.entity_description.key in (
                METRIC_MEMORY_USAGE_BYTES,
                METRIC_MEMORY_USAGE_PCT,
            ):
                return {PROPERTY_MEMORY_SIZE: resource_data.get(PROPERTY_MEMORY_SIZE)}
            # Set the swap size attribute
            if self.entity_description.key in (
                METRIC_SWAP_USAGE_BYTES,
                METRIC_SWAP_USAGE_PCT,
            ):
                return {PROPERTY_SWAP_SIZE: resource_data.get(PROPERTY_SWAP_SIZE)}
            # Set the disk size attribute
            if self.entity_description.key in (
                METRIC_DISK_USAGE_BYTES,
                METRIC_DISK_USAGE_PCT,
            ):
                disk_sizes = resource_data.get(PROPERTY_DISK_SIZE)
                attributes = {}
                if self.identity and disk_sizes:
                    # Return the disk size for the specific filesystem
                    if self.identity in disk_sizes:
                        # Value of PROPERTY_DISK_SIZE is the translation key
                        attributes[PROPERTY_DISK_SIZE] = disk_sizes[self.identity]
                # Return the device of the specific filesystem if known
                resource_info = self.coordinator.resources.get(resource)
                if self.identity and resource_info and resource_info.filesystem_devices:
                    device = resource_info.filesystem_devices.get(self.identity)
                    if device:
                        attributes[PROPERTY_DISK_DEVICE] = device
                if attributes:
                    return attributes
            # Set the network attribute
            if self.entity_description.key in (
                METRIC_NETWORK_RECEIVE_BYTES,
                METRIC_NETWORK_TRANSMIT_BYTES,
            ):
                network_speed = resource_data.get(PROPERTY_NETWORK_SPEED)
                if network_speed:
                    # Return the network speed for the specific interface
                    if self.identity and self.identity in network_speed:
                        # Value of PROPERTY_NETWORK_SPEED is the translation key
                        return {PROPERTY_NETWORK_SPEED: network_speed[self.identity]}
            return None
