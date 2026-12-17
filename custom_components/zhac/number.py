# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Numbers: a writable number of a device (an offset, a delay, a setpoint that is not a thermostat's)."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities
from .values import native_value, set_values


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "number", ZhacNumber)


class ZhacNumber(ZhacEntity, NumberEntity):
    @property
    def native_min_value(self) -> float:
        return float(self.spec.native_min or 0)  # a number spec always has its range

    @property
    def native_max_value(self) -> float:
        return float(self.spec.native_max or 0)

    @property
    def native_step(self) -> float | None:
        return self.spec.native_step

    @property
    def mode(self) -> NumberMode:
        return NumberMode(self.spec.extra.get("mode", NumberMode.AUTO))

    @property
    def native_unit_of_measurement(self) -> str | None:
        return self.spec.unit

    @property
    def native_value(self) -> float | None:
        value: float | None = native_value(self.spec, self.device.attrs.get(self.spec.keys["value"]))
        return value

    async def async_set_native_value(self, value: float) -> None:
        await self.async_command(set_values(self.spec, "value", value))
