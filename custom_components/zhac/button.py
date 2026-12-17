# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The hub's Identify button: the hub beeps and blinks its LED, so it can be found on a shelf."""

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .api import HubError
from .const import DOMAIN
from .hub import ZhacHub


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    hub = entry.runtime_data
    assert hub.info is not None  # async_start read it
    if hub.info.identify:  # a board with neither speaker nor LED, or an older hub, offers none
        async_add_entities([ZhacIdentifyButton(hub)])


class ZhacIdentifyButton(ButtonEntity):
    _attr_device_class = ButtonDeviceClass.IDENTIFY
    _attr_entity_category = EntityCategory.CONFIG
    _attr_has_entity_name = True  # no name of its own: the device class names it ("Identify")
    _attr_should_poll = False

    def __init__(self, hub: ZhacHub) -> None:
        assert hub.info is not None
        self.hub = hub
        self._attr_unique_id = f"{hub.info.mac}_identify"
        # the hub's own device, the one __init__.py registers
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, hub.info.mac)})

    @property
    def available(self) -> bool:
        return self.hub.connected

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.hub.add_availability_listener(self.async_write_ha_state))

    async def async_press(self) -> None:
        try:
            await self.hub.async_identify()
        except HubError as err:  # the hub's own refusal text ("muted"), or the link's
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="identify_failed",
                translation_placeholders={"error": str(err)},
            ) from err
