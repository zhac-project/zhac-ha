# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Lights: a writable state with a brightness, and the colour temperature and colours the device has."""

import math
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_HS_COLOR,
    ATTR_XY_COLOR,
    DEFAULT_MAX_KELVIN,
    DEFAULT_MIN_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities, checked
from .values import light_off_values, light_on_values, light_state


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "light", ZhacLight)


class ZhacLight(ZhacEntity, LightEntity):
    # No transition: no expose carries one (mapping.py gives a light no such role), so the feature is not offered and
    # Home Assistant drops the parameter before it gets here.

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        # The mapping's own modes: "brightness" alone, or any of color_temp / xy / hs (no onoff, white or rgb), which
        # is a set Home Assistant takes.
        return {ColorMode(mode) for mode in self.spec.extra.get("color_modes") or ("brightness",)}

    @property
    def is_on(self) -> bool | None:
        return light_state(self.spec, self.device.attrs).on

    @property
    def brightness(self) -> int | None:
        return light_state(self.spec, self.device.attrs).brightness

    @property
    def color_mode(self) -> ColorMode | None:
        mode = light_state(self.spec, self.device.attrs).color_mode
        return None if mode is None else ColorMode(mode)

    @property
    def color_temp_kelvin(self) -> int | None:
        return light_state(self.spec, self.device.attrs).color_temp_kelvin

    @property
    def xy_color(self) -> tuple[float, float] | None:
        return light_state(self.spec, self.device.attrs).xy

    @property
    def hs_color(self) -> tuple[float, float] | None:
        return light_state(self.spec, self.device.attrs).hs

    @property
    def min_color_temp_kelvin(self) -> int:
        """The warmest: the device's longest wavelength in mireds, as Home Assistant's own floor(1e6 / mired)."""
        return _kelvin(self.spec.extra.get("max_mireds"), DEFAULT_MIN_KELVIN)

    @property
    def max_color_temp_kelvin(self) -> int:
        return _kelvin(self.spec.extra.get("min_mireds"), DEFAULT_MAX_KELVIN)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_command(
            checked(
                light_on_values,
                self.spec,
                brightness=kwargs.get(ATTR_BRIGHTNESS),
                color_temp_kelvin=kwargs.get(ATTR_COLOR_TEMP_KELVIN),
                xy=kwargs.get(ATTR_XY_COLOR),
                hs=kwargs.get(ATTR_HS_COLOR),
            )
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_command(checked(light_off_values, self.spec))


def _kelvin(mireds: Any, default: int) -> int:
    return math.floor(1_000_000 / mireds) if isinstance(mireds, int | float) and mireds > 0 else default
