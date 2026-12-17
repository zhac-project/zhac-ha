# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Covers: a state that speaks OPEN / CLOSE (/ STOP) and / or a writable position, with a tilt where there is one."""

from typing import Any

from homeassistant.components.cover import ATTR_POSITION, ATTR_TILT_POSITION, CoverEntity, CoverEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities, checked
from .values import cover_state, cover_values


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "cover", ZhacCover)


class ZhacCover(ZhacEntity, CoverEntity):
    _closed: bool | None = None  # what the cover showed last: a stop with no position leaves it so

    @property
    def supported_features(self) -> CoverEntityFeature:
        # Only what the device has a word or a role for: an open / close / stop it cannot say is not offered.
        features = CoverEntityFeature(0)
        for word, feature in (
            ("open", CoverEntityFeature.OPEN),
            ("close", CoverEntityFeature.CLOSE),
            ("stop", CoverEntityFeature.STOP),
        ):
            if word in self.spec.extra:
                features |= feature
        if "position" in self.spec.keys:
            features |= CoverEntityFeature.SET_POSITION
        if "tilt" in self.spec.keys:
            features |= CoverEntityFeature.SET_TILT_POSITION
        return features

    @property
    def current_cover_position(self) -> int | None:
        return cover_state(self.spec, self.device.attrs).position

    @property
    def current_cover_tilt_position(self) -> int | None:
        return cover_state(self.spec, self.device.attrs).tilt

    @property
    def is_closed(self) -> bool | None:
        self._closed = cover_state(self.spec, self.device.attrs, was_closed=self._closed).is_closed
        return self._closed

    # The hub's covers do not say "opening" / "closing" (the exposes' words are OPEN / CLOSE / STOP), so these are
    # false in practice; a device that did say so would show it.
    @property
    def is_opening(self) -> bool | None:
        return cover_state(self.spec, self.device.attrs).is_opening

    @property
    def is_closing(self) -> bool | None:
        return cover_state(self.spec, self.device.attrs).is_closing

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self.async_command(checked(cover_values, self.spec, command="open"))

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self.async_command(checked(cover_values, self.spec, command="close"))

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self.async_command(checked(cover_values, self.spec, command="stop"))

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        await self.async_command(checked(cover_values, self.spec, position=kwargs[ATTR_POSITION]))

    async def async_set_cover_tilt_position(self, **kwargs: Any) -> None:
        await self.async_command(checked(cover_values, self.spec, tilt=kwargs[ATTR_TILT_POSITION]))
