# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Fans: on / off, and preset modes where the device has speeds by name (no percentage: the hub has none)."""

from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities, checked
from .values import fan_state, fan_values


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "fan", ZhacFan)


class ZhacFan(ZhacEntity, FanEntity):
    @property
    def supported_features(self) -> FanEntityFeature:
        # A power word is what a switch needs; a fan_mode with only "off" has none to turn on with.
        features = FanEntityFeature(0)
        if self.spec.extra.get("presets"):
            features |= FanEntityFeature.PRESET_MODE
        if self.spec.extra.get("on") is not None:
            features |= FanEntityFeature.TURN_ON
        if self.spec.extra.get("off") is not None:
            features |= FanEntityFeature.TURN_OFF
        return features

    @property
    def is_on(self) -> bool | None:
        return fan_state(self.spec, self.device.attrs)[0]

    @property
    def preset_mode(self) -> str | None:
        return fan_state(self.spec, self.device.attrs)[1]

    @property
    def preset_modes(self) -> list[str] | None:
        return list(self.spec.extra.get("presets", ()))

    async def async_turn_on(self, percentage: int | None = None, preset_mode: str | None = None, **kwargs: Any) -> None:
        await self.async_command(checked(fan_values, self.spec, on=True, preset=preset_mode))

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_command(checked(fan_values, self.spec, on=False))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self.async_command(checked(fan_values, self.spec, preset=preset_mode))
