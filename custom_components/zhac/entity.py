# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The base of every ZHAC entity: one spec of one device, kept current by the hub's pushes."""

from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import CONNECTION_ZIGBEE, DeviceInfo, async_get_device_id_by_identifier
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .hub import ZhacDevice, ZhacHub
from .mapping import EntitySpec


def _colon_ieee(ieee_hex: str) -> str:
    return ":".join(ieee_hex[i : i + 2] for i in range(0, len(ieee_hex), 2))


class ZhacEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: ZhacHub, device: ZhacDevice, spec: EntitySpec) -> None:
        self.hub = hub
        self.device = device  # the hub updates this object in place
        self.spec = spec
        self._attr_unique_id = f"{device.ieee_hex}_{spec.key}"
        self._attr_name = spec.name  # None: the device's main entity, named like the device
        self._attr_entity_category = EntityCategory(spec.entity_category) if spec.entity_category else None

    @property
    def device_info(self) -> DeviceInfo:
        entry = self.platform.config_entry  # the platform is set before this is read, and the hub device exists
        assert entry is not None
        assert self.hub.info is not None
        return DeviceInfo(
            identifiers={(DOMAIN, self.device.ieee_hex)},
            connections={(CONNECTION_ZIGBEE, _colon_ieee(self.device.ieee_hex))},
            name=self.device.name,
            manufacturer=self.device.vendor,
            model=self.device.model,
            via_device_id=async_get_device_id_by_identifier(
                self.hass, (DOMAIN, self.hub.info.mac), config_entry_id=entry.entry_id
            ),
        )

    @property
    def available(self) -> bool:
        return self.hub.connected and not self.device.offline

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.hub.add_state_listener(self.device.ieee_hex, self.async_write_ha_state))
        self.async_on_remove(self.hub.add_availability_listener(self.async_write_ha_state))
