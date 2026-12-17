# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Sensors: a read-only number, word or text of a device."""

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities
from .hub import ZhacDevice, ZhacHub
from .mapping import SUPPORT_SPEC, EntitySpec
from .values import native_value


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "sensor", _make_sensor)


def _make_sensor(hub: ZhacHub, device: ZhacDevice, spec: EntitySpec) -> ZhacEntity:
    return (ZhacSupportSensor if spec is SUPPORT_SPEC else ZhacSensor)(hub, device, spec)


class ZhacSensor(ZhacEntity, SensorEntity):
    @property
    def device_class(self) -> SensorDeviceClass | None:
        return SensorDeviceClass(self.spec.device_class) if self.spec.device_class else None

    @property
    def state_class(self) -> SensorStateClass | None:
        return SensorStateClass(self.spec.state_class) if self.spec.state_class else None

    @property
    def native_unit_of_measurement(self) -> str | None:
        return self.spec.unit

    @property
    def native_value(self) -> Any:
        return native_value(self.spec, self.device.attrs.get(self.spec.keys["value"]))


class ZhacSupportSensor(ZhacEntity, SensorEntity):
    """The hub's support level of the device (definition, generic_partial, ...) and what it misses, for bug reports."""

    _attr_entity_registry_enabled_default = False

    @property
    def native_value(self) -> str | None:
        return self.device.support

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"gaps": self.device.support_gaps}
