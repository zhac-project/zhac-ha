# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Texts: a writable text of a device."""

from homeassistant.components.text import TextEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities
from .values import native_value

# Below U+0020 the hub stores a character as it is and writes it unescaped into its JSON, which no frame survives.
_ALLOWED_CONTROL = "\t\n\r"


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "text", ZhacText)


class ZhacText(ZhacEntity, TextEntity):
    @property
    def native_value(self) -> str | None:
        value: str | None = native_value(self.spec, self.device.attrs.get(self.spec.keys["value"]))
        # Home Assistant raises on a state longer than its limit, which would end the hub's listener call.
        return value if value is None or len(value) <= self.max else None

    async def async_set_value(self, value: str) -> None:
        if any(c < " " and c not in _ALLOWED_CONTROL for c in value):
            raise ServiceValidationError("Text can't contain control characters")
        # The exact string, unlike a select option: "0001" and "true" are texts here, not a number and a bool.
        await self.async_command({self.spec.keys["value"]: value})
