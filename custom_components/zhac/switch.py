# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Switches: a writable on / off of a device."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities
from .values import is_on, set_values


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "switch", ZhacSwitch)


class ZhacSwitch(ZhacEntity, SwitchEntity):
    @property
    def is_on(self) -> bool | None:
        return is_on(self.spec, self.device.attrs.get(self.spec.keys["state"]))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_command(set_values(self.spec, "state", True))

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_command(set_values(self.spec, "state", False))
