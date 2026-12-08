"""Regression tests for DeviceInfo API compatibility."""

import importlib.util
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType

try:
    from homeassistant.helpers.typing import Undefined
except ImportError:  # Home Assistant before 2026.12
    from homeassistant.helpers.typing import UNDEFINED as Undefined

from custom_components.openmetrics import entity as entity_module
from custom_components.openmetrics.const import (
    DOMAIN,
    RESOURCE_TYPE_CONTAINER,
    RESOURCE_TYPE_NODE,
)
from custom_components.openmetrics.coordinator import (
    OpenMetricsDataUpdateCoordinator,
)
from custom_components.openmetrics.entity import create_device_info, device_info_attr
from custom_components.openmetrics.metrics.data import ResourceInfoData
from custom_components.openmetrics.sensor import OpenMetricsSensor
from custom_components.openmetrics.telegraf_entities import (
    TelegrafBinarySensor,
    TelegrafSensor,
)

from .helpers import CONTENT_TYPE, load_fixture
from .test_integration import HOST, REQUEST, _entry

FIELDS = (
    "name",
    "identifiers",
    "model",
    "serial_number",
    "via_device",
    "sw_version",
    "entry_type",
    "manufacturer",
)


class ObjectDeviceInfo:
    """DeviceInfo variant of newer Home Assistant: attributes, no mapping API."""

    def __init__(self, **kwargs) -> None:
        """Set all fields, unset ones to Undefined."""
        for field in FIELDS:
            setattr(self, field, kwargs.get(field, Undefined))

    def _deprecated(self, *args, **kwargs):
        raise AssertionError("Deprecated DeviceInfo mapping API used")

    get = __getitem__ = __setitem__ = __contains__ = keys = items = _deprecated
    values = __iter__ = __len__ = _deprecated


@pytest.fixture(params=["plain_dict", "object"])
def device_info_api(request, monkeypatch):
    """Simulate both the legacy plain-dict and the attribute based DeviceInfo."""
    variant = dict if request.param == "plain_dict" else ObjectDeviceInfo
    monkeypatch.setattr(entity_module, "DeviceInfo", variant)
    return request.param


def _resource(rtype="generic", **kwargs) -> ResourceInfoData:
    return ResourceInfoData(type=rtype, name="res", **kwargs)


def test_attr_helper_handles_none_undefined_and_missing():
    """None, Undefined and missing attributes are all reported as None."""
    assert device_info_attr(ObjectDeviceInfo(model=None), "model") is None
    assert device_info_attr(ObjectDeviceInfo(), "model") is None
    assert device_info_attr(SimpleNamespace(), "model") is None
    assert device_info_attr({"model": Undefined}, "model") is None
    assert device_info_attr({}, "model") is None
    assert device_info_attr(ObjectDeviceInfo(model="m"), "model") == "m"
    assert device_info_attr({"model": "m"}, "model") == "m"


def test_create_device_info_generic(device_info_api):
    """Generic resources only get name and identifiers."""
    info = create_device_info("h_res", _resource())
    assert device_info_attr(info, "name") == "res"
    assert device_info_attr(info, "identifiers") == {(DOMAIN, "h_res")}
    for field in ("model", "serial_number", "via_device", "sw_version", "entry_type"):
        assert device_info_attr(info, field) is None


def test_create_device_info_node(device_info_api):
    """Nodes combine software and version and keep optional attributes."""
    res = _resource(
        RESOURCE_TYPE_NODE,
        software="Linux",
        version="6.1",
        model="Pi",
        serial_number="42",
    )
    info = create_device_info("h_res", res, ("openmetrics", "parent"))
    assert device_info_attr(info, "sw_version") == "Linux 6.1"
    assert device_info_attr(info, "model") == "Pi"
    assert device_info_attr(info, "serial_number") == "42"
    assert device_info_attr(info, "via_device") == ("openmetrics", "parent")
    assert device_info_attr(info, "entry_type") is None
    only_software = create_device_info(
        "h_res", _resource(RESOURCE_TYPE_NODE, software="Linux")
    )
    assert device_info_attr(only_software, "sw_version") == "Linux"


def test_create_device_info_container(device_info_api):
    """Containers are services with the plain version."""
    info = create_device_info(
        "h_res", _resource(RESOURCE_TYPE_CONTAINER, version="1.2")
    )
    assert device_info_attr(info, "sw_version") == "1.2"
    assert device_info_attr(info, "entry_type") == DeviceEntryType.SERVICE


def _sensor(info, key) -> OpenMetricsSensor:
    description = SimpleNamespace(key=key, translation_key=None)
    coordinator = MagicMock()
    coordinator.data = {"res": {"x": 5}}
    sensor = OpenMetricsSensor.__new__(OpenMetricsSensor)
    sensor.coordinator = coordinator
    sensor.entity_description = description
    sensor.device_info = info
    sensor.identity = None
    return sensor


def test_sensor_value_and_availability_do_not_use_mapping_api(device_info_api):
    """Sensor lookups work without the deprecated mapping interface."""
    sensor = _sensor(create_device_info("h_res", _resource()), "x")
    assert sensor.native_value == 5
    with patch.object(OpenMetricsSensor.__mro__[1], "available", True):
        assert sensor.available is True


def test_sensor_without_name_has_no_value(device_info_api):
    """An undefined or None name yields no value."""
    info = create_device_info("h_res", _resource())
    identifiers = device_info_attr(info, "identifiers")
    info = (
        ObjectDeviceInfo(identifiers=identifiers)
        if device_info_api == "object"
        else {"identifiers": identifiers}
    )
    assert _sensor(info, "x").native_value is None


@pytest.mark.parametrize(
    ("resource", "expected"),
    [
        (_resource(), ("n/a", "n/a", "n/a")),
        (
            _resource(model="Pi", serial_number="7", software="L", version="1"),
            ("Pi", "n/a", "7"),
        ),
        (
            _resource(RESOURCE_TYPE_NODE, software="L", version="1", model="Pi"),
            ("Pi", "L 1", "n/a"),
        ),
        (_resource(RESOURCE_TYPE_CONTAINER, version="2.0"), ("n/a", "res 2.0", "n/a")),
        (_resource(RESOURCE_TYPE_CONTAINER), ("n/a", "res", "n/a")),
    ],
)
def test_device_attributes_fallbacks(device_info_api, resource, expected):
    """Model, software and serial number fall back to n/a."""
    sensor = _sensor(create_device_info("h_res", resource), "device_name")
    sensor.coordinator.__class__ = OpenMetricsDataUpdateCoordinator
    props = sensor.extra_state_attributes
    assert tuple(props.values()) == expected


def test_telegraf_resource_lookup(device_info_api):
    """Telegraf sensors and binary sensors resolve their resource."""
    for cls in (TelegrafSensor, TelegrafBinarySensor):
        entity = cls.__new__(cls)
        entity.device_info = create_device_info("h_res", _resource())
        entity.coordinator = MagicMock(data={"res": {"a": 1}})
        assert entity._resource_data() == {"a": 1}  # noqa: SLF001
        entity.coordinator.data = {}
        assert entity._resource_data() is None  # noqa: SLF001


class StrictDeviceInfo(dict):
    """TypedDict-like DeviceInfo failing on mapping access outside the adapter."""

    def _check(self):
        """Allow access only through the adapter."""
        if sys._getframe(2).f_code.co_name != "device_info_attr":  # noqa: SLF001
            raise AssertionError("Deprecated DeviceInfo mapping API used")

    def get(self, *args):
        """Guarded get."""
        self._check()
        return super().get(*args)

    def __getitem__(self, key):
        """Guarded item access."""
        self._check()
        return super().__getitem__(key)


async def test_setup_with_guarded_legacy_dict_device_info(
    hass: HomeAssistant, monkeypatch
):
    """Legacy dict path only: guarded dict subclass, not the modern API."""
    monkeypatch.setattr(entity_module, "DeviceInfo", StrictDeviceInfo)
    text = load_fixture("telegraf_sweh00.prom")
    entry = _entry(["cpu_usage_pct", "load_average_1m"], ["sweh00"])
    entry.add_to_hass(hass)
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    device = dr.async_get(hass).async_get_device(
        identifiers={(DOMAIN, f"{HOST}_sweh00")}
    )
    assert device
    assert device.name == "sweh00"
    entities = er.async_entries_for_device(er.async_get(hass), device.id)
    assert entities
    assert all(e.unique_id.startswith(f"{HOST}_sweh00_") for e in entities)
    assert all(hass.states.get(e.entity_id) for e in entities)


async def test_setup_with_installed_device_info(
    hass: HomeAssistant,
):
    """Setup, registration and unique IDs with the installed DeviceInfo."""
    text = load_fixture("telegraf_sweh00.prom")
    entry = _entry(["cpu_usage_pct", "load_average_1m"], ["sweh00"])
    entry.add_to_hass(hass)
    with patch(REQUEST, return_value=(text, CONTENT_TYPE)):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    device = dr.async_get(hass).async_get_device(
        identifiers={(DOMAIN, f"{HOST}_sweh00")}
    )
    assert device
    assert device.name == "sweh00"
    entities = er.async_entries_for_device(er.async_get(hass), device.id)
    assert entities
    assert all(e.unique_id.startswith(f"{HOST}_sweh00_") for e in entities)
    assert all(hass.states.get(e.entity_id) for e in entities)


def _load_entity_module(monkeypatch, fake: ModuleType):
    """Import a fresh copy of entity.py against a fake helpers.typing module."""
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.typing", fake)
    spec = importlib.util.spec_from_file_location(
        "custom_components.openmetrics._entity_copy", entity_module.__file__
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_modern_sentinel_does_not_touch_legacy_alias(monkeypatch):
    """With Undefined available, UNDEFINED is never accessed."""
    modern = object()

    class Fake(ModuleType):
        def __getattr__(self, name):
            if name in ("UNDEFINED", "UndefinedType"):
                raise AssertionError(f"Deprecated {name} accessed")
            raise AttributeError(name)

    fake = Fake("homeassistant.helpers.typing")
    fake.Undefined = modern
    module = _load_entity_module(monkeypatch, fake)
    assert module.Undefined is modern
    assert module.device_info_attr(SimpleNamespace(model=modern), "model") is None
    assert module.device_info_attr({"model": modern}, "model") is None
    assert module.device_info_attr({"model": "m"}, "model") == "m"


def test_legacy_sentinel_fallback(monkeypatch):
    """Without Undefined, the legacy UNDEFINED sentinel is used."""
    legacy = object()
    fake = ModuleType("homeassistant.helpers.typing")
    fake.UNDEFINED = legacy
    module = _load_entity_module(monkeypatch, fake)
    assert module.Undefined is legacy
    assert module.device_info_attr(SimpleNamespace(model=legacy), "model") is None
    assert module.device_info_attr(SimpleNamespace(model="m"), "model") == "m"
