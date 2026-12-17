# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Climates: a thermostat or TRV, one entity out of its setpoint, mode, preset, running state and fan mode."""

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities, checked
from .values import climate_state, climate_values


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "climate", ZhacClimate)


class ZhacClimate(ZhacEntity, ClimateEntity):
    @property
    def supported_features(self) -> ClimateEntityFeature:
        keys, modes = self.spec.keys, self.spec.extra.get("hvac_modes", ())
        features = ClimateEntityFeature.TARGET_TEMPERATURE
        if "fan" in keys:
            features |= ClimateEntityFeature.FAN_MODE
        if "preset" in keys:
            features |= ClimateEntityFeature.PRESET_MODE
        # Home Assistant's own turn on / off go through set_hvac_mode: off needs an "off" mode, on a mode to go to
        # (the only other one beside "off", else heat or cool). A heater with no mode switch has no power to switch.
        if "mode" in keys:
            if HVACMode.OFF in modes:
                features |= ClimateEntityFeature.TURN_OFF
            if (len(modes) == 2 and HVACMode.OFF in modes) or HVACMode.HEAT in modes or HVACMode.COOL in modes:
                features |= ClimateEntityFeature.TURN_ON
        return features

    @property
    def temperature_unit(self) -> str:
        return UnitOfTemperature(self.spec.unit or UnitOfTemperature.CELSIUS)

    @property
    def min_temp(self) -> float:
        low = self.spec.extra.get("min_temp")
        return float(low) if low is not None else super().min_temp

    @property
    def max_temp(self) -> float:
        high = self.spec.extra.get("max_temp")
        return float(high) if high is not None else super().max_temp

    @property
    def target_temperature_step(self) -> float | None:
        return self.spec.extra.get("temp_step")

    @property
    def hvac_modes(self) -> list[HVACMode]:
        return [HVACMode(mode) for mode in self.spec.extra.get("hvac_modes", ())]

    @property
    def preset_modes(self) -> list[str] | None:
        # No "none": the mapping drops the device's, and a write of Home Assistant's would have no word to go as.
        return list(self.spec.extra.get("presets", ()))

    @property
    def fan_modes(self) -> list[str] | None:
        return list(self.spec.extra.get("fan_modes", ()))

    @property
    def current_temperature(self) -> float | None:
        return climate_state(self.spec, self.device.attrs).current

    @property
    def target_temperature(self) -> float | None:
        return climate_state(self.spec, self.device.attrs).target

    @property
    def hvac_mode(self) -> HVACMode | None:
        mode = climate_state(self.spec, self.device.attrs).hvac_mode
        return None if mode is None else HVACMode(mode)

    @property
    def hvac_action(self) -> HVACAction | None:
        action = climate_state(self.spec, self.device.attrs).hvac_action
        return None if action is None else HVACAction(action)

    @property
    def preset_mode(self) -> str | None:
        return climate_state(self.spec, self.device.attrs).preset

    @property
    def fan_mode(self) -> str | None:
        return climate_state(self.spec, self.device.attrs).fan_mode

    async def async_set_temperature(self, **kwargs: Any) -> None:
        mode = kwargs.get(ATTR_HVAC_MODE)  # not checked by Home Assistant's service; climate_values does
        await self.async_command(
            checked(
                climate_values,
                self.spec,
                target=kwargs.get(ATTR_TEMPERATURE),
                hvac_mode=None if mode is None else str(mode),
            )
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self.async_command(checked(climate_values, self.spec, hvac_mode=str(hvac_mode)))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self.async_command(checked(climate_values, self.spec, preset=preset_mode))

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self.async_command(checked(climate_values, self.spec, fan_mode=fan_mode))
