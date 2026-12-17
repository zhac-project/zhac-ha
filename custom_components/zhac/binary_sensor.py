# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Binary sensors: a read-only on / off of a device (contact, leak, occupancy, ...)."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities
from .values import is_on


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "binary_sensor", ZhacBinarySensor)


class ZhacBinarySensor(ZhacEntity, BinarySensorEntity):
    @property
    def device_class(self) -> BinarySensorDeviceClass | None:
        return BinarySensorDeviceClass(self.spec.device_class) if self.spec.device_class else None

    @property
    def is_on(self) -> bool | None:
        return is_on(self.spec, self.device.attrs.get(self.spec.keys["value"]))
