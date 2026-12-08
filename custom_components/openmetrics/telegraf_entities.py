"""Entities of the extended Telegraf metrics, created from the catalog."""

import hashlib
import re
from collections.abc import Iterable
from typing import Any

import voluptuous as vol
from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)
from homeassistant.helpers.typing import StateType
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import CONF_TELEGRAF_RESOURCES
from .entity import OpenMetricsBaseEntity, create_device_info, device_info_attr
from .metrics.data import ResourceInfoData
from .providers.telegraf_catalog import (
    BINARY_SENSOR,
    DISK,
    FILTERED_SCOPES,
    HOST,
    IFACE,
    OUTPUT,
    PG,
    PLUGIN,
    SCOPE_PLACEHOLDER,
    SENSOR,
    SPECS_BY_KEY,
    SPECS_OF_GROUP,
    UNIT,
    Spec,
    is_selected,
    selection_token,
)
from .providers.telegraf_extended import UNAVAILABLE_KEY

_UNSAFE = re.compile(r"[^a-z0-9_]")


def entity_object_id(base: str, identity: str | None) -> str:
    """Return a deterministic, collision-free entity ID part.

    Identities are lower-cased and reduced to ``[a-z0-9_]``. If this changes the
    identity, a short hash of the original identity keeps different identities
    (e.g. ``eth-0`` and ``eth_0``) apart.
    """
    base = _UNSAFE.sub("_", base.lower().replace(".", "_").replace(":", "_"))
    if not identity:
        return base
    slug = _UNSAFE.sub("_", identity.lower())
    if slug != identity:
        slug += "_" + hashlib.sha1(identity.encode()).hexdigest()[:6]  # noqa: S324
    return f"{base}_{slug}"


class _TelegrafEntity(OpenMetricsBaseEntity):
    """Common behaviour of the entities created from catalog specs."""

    _attr_has_entity_name = True
    _domain = SENSOR

    def __init__(
        self,
        coordinator: DataUpdateCoordinator,
        description: Any,
        device_info: DeviceInfo,
        identity: str | None,
    ) -> None:
        """Initialize the entity."""
        self.entity_description = description
        self.identity = identity
        super().__init__(coordinator, device_info)
        base = self._attr_unique_id or ""
        if identity:
            self._attr_unique_id = f"{base}_{identity}"
        self.entity_id = f"{self._domain}.{entity_object_id(base, identity)}"

    @property
    def _data_key(self) -> str:
        key = self.entity_description.key
        return f"{key}_{self.identity}" if self.identity else key

    def _resource_data(self) -> dict | None:
        resource = device_info_attr(self.device_info, "name")
        if not resource or not self.coordinator.data:
            return None
        return self.coordinator.data.get(resource)

    @property
    def available(self) -> bool:
        """Return False for vanished resources and uncollected sources."""
        if not super().available:
            return False
        data = self._resource_data()
        if data is None or self._data_key not in data:
            return False
        return self._data_key not in data.get(UNAVAILABLE_KEY, ())

    def _value(self) -> Any:
        data = self._resource_data()
        return None if data is None else data.get(self._data_key)


class TelegrafSensor(_TelegrafEntity, SensorEntity):
    """Sensor created from a catalog spec."""

    entity_description: SensorEntityDescription

    @property
    def native_value(self) -> StateType:
        """Return the state of the sensor."""
        return self._value()


class TelegrafBinarySensor(_TelegrafEntity, BinarySensorEntity):
    """Binary sensor created from a catalog spec."""

    _domain = BINARY_SENSOR
    entity_description: BinarySensorEntityDescription

    @property
    def is_on(self) -> bool | None:
        """Return the state of the binary sensor."""
        value = self._value()
        return value if isinstance(value, bool) else None


def _description(spec: Spec, identity: str, label: str) -> Any:
    placeholders = (
        None if spec.scope == HOST else {SCOPE_PLACEHOLDER[spec.scope]: label}
    )
    common: dict[str, Any] = {
        "key": spec.key,
        "translation_key": spec.key,
        "translation_placeholders": placeholders,
        "device_class": spec.device_class,
        "entity_category": EntityCategory.DIAGNOSTIC if spec.diagnostic else None,
        "entity_registry_enabled_default": spec.enabled_by_default,
        "icon": spec.icon,
    }
    if spec.platform == BINARY_SENSOR:
        return BinarySensorEntityDescription(**common)
    return SensorEntityDescription(
        **common,
        state_class=spec.state_class,
        native_unit_of_measurement=spec.unit,
        suggested_unit_of_measurement=spec.suggested_unit,
        suggested_display_precision=spec.precision,
        options=list(spec.options) if spec.options else None,
    )


# Language neutral kind shown in front of the name of a selectable resource
_KINDS = {
    UNIT: "systemd",
    IFACE: "net",
    DISK: "disk",
    PG: "postgresql",
    PLUGIN: "telegraf input",
    OUTPUT: "telegraf output",
}


def selectable_resources(
    resources: Iterable[ResourceInfoData],
) -> tuple[dict[str, str], list[str]]:
    """Return the discovered resources of the filtered scopes.

    The result is a mapping of selection tokens to labels and the tokens which
    are selected by default.
    """
    hosts = [r for r in resources if not r.is_virtual and r.scoped_metrics]
    options: dict[str, str] = {}
    default: list[str] = []
    for resource in hosts:
        assert resource.scoped_metrics is not None  # noqa: S101
        labels = resource.scoped_labels or {}
        for scope in FILTERED_SCOPES:
            identities = resource.scoped_metrics.get(scope, {})
            siblings = identities if scope == DISK else ()
            for identity in sorted(identities):
                token = selection_token(resource.name, scope, identity)
                name = labels.get(scope, {}).get(identity, identity)
                prefix = f"{resource.name}: " if len(hosts) > 1 else ""
                options[token] = f"{prefix}{_KINDS[scope]} · {name}"
                if is_selected(None, resource.name, scope, identity, siblings):
                    default.append(token)
    return options, default


def resource_field(suggested: list[str]) -> vol.Optional:
    """Return the form field of the resource selection."""
    return vol.Optional(
        CONF_TELEGRAF_RESOURCES, description={"suggested_value": suggested}
    )


def resource_selector(options: dict[str, str]) -> SelectSelector:
    """Return the selector of the discoverable resources."""
    return SelectSelector(
        SelectSelectorConfig(
            options=[SelectOptionDict(value=k, label=v) for k, v in options.items()],
            multiple=True,
            mode=SelectSelectorMode.DROPDOWN,
        )
    )


def create_telegraf_entities(
    resource: ResourceInfoData,
    host: str,
    coordinator: DataUpdateCoordinator,
    metric_keys: list[str],
    platform: str,
) -> list[Any]:
    """Create the entities of the selected metric groups of a resource."""
    if resource.is_virtual or not resource.scoped_metrics:
        return []
    groups = {key for key in metric_keys if key in SPECS_OF_GROUP}
    if not groups:
        return []
    device_info = create_device_info(f"{host}_{resource.name}", resource)
    labels = resource.scoped_labels or {}
    selection = getattr(coordinator, "selected_resources", None)
    if not isinstance(selection, frozenset):
        selection = None
    entity_class = TelegrafBinarySensor if platform == BINARY_SENSOR else TelegrafSensor
    entities = []
    for scope, identities in sorted(resource.scoped_metrics.items()):
        siblings = identities if scope == DISK else ()
        for identity, keys in sorted(identities.items()):
            if not is_selected(selection, resource.name, scope, identity, siblings):
                continue
            for key in sorted(keys):
                spec = SPECS_BY_KEY[key]
                if spec.group not in groups or spec.platform != platform:
                    continue
                description = _description(
                    spec,
                    identity,
                    labels.get(scope, {}).get(identity, identity),
                )
                entities.append(
                    entity_class(
                        coordinator,
                        description,
                        device_info,
                        None if scope == HOST else identity,
                    )
                )
    return entities
