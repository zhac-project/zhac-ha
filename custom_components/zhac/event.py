# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Events: the presses of a button or remote (the device's `action`).

Every press also goes on the bus as `zhac_action` ({device_id, ieee, key, action}), which the device triggers listen
to. That is the setup's job, not the entity's, so a press reaches the triggers whether or not the event entity is
enabled.
"""

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import async_get_device_id_by_identifier
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .const import DOMAIN, EVENT_ACTION
from .entity import ZhacEntity, async_setup_platform_entities


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    hub = entry.runtime_data

    @callback
    def fire(ieee_hex: str, key: str, action: str) -> None:
        device = hub.devices[ieee_hex]  # the hub tells of the presses of a device it has
        hass.bus.async_fire(
            EVENT_ACTION,
            {
                "device_id": async_get_device_id_by_identifier(
                    hass, (DOMAIN, hub.identity(device)), config_entry_id=entry.entry_id
                ),
                "ieee": device.ieee,
                "key": key,
                "action": action,
            },
        )

    entry.async_on_unload(hub.add_action_listener(fire))
    async_setup_platform_entities(hass, entry, async_add_entities, "event", ZhacEvent)


class ZhacEvent(ZhacEntity, EventEntity):
    @property
    def event_types(self) -> list[str]:
        return [option for option in self.spec.options if option]

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.hub.add_action_listener(self._on_action))

    @callback
    def _on_action(self, ieee_hex: str, key: str, action: str) -> None:
        # A word the device did not list is no event type: Home Assistant would refuse it.
        if ieee_hex == self.device.ieee_hex and key == self.spec.keys["value"] and action in self.event_types:
            self._trigger_event(action)
            self.async_write_ha_state()
