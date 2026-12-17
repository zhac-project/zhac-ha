# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Selects: a writable choice of a device, one of the words its expose lists."""

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities
from .values import native_value, set_values


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "select", ZhacSelect)


class ZhacSelect(ZhacEntity, SelectEntity):
    @property
    def options(self) -> list[str]:
        return list(self.spec.options)

    @property
    def current_option(self) -> str | None:
        option = native_value(self.spec, self.device.attrs.get(self.spec.keys["value"]))
        return option if option in self.spec.options else None  # a word the device did not list is no choice

    async def async_select_option(self, option: str) -> None:
        await self.async_command(set_values(self.spec, "value", option))
