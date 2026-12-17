# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Locks: a lock_state that is 1 / 0, or a worded one that LOCK / UNLOCK on `state` writes to."""

from typing import Any

from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .entity import ZhacEntity, async_setup_platform_entities, checked
from .values import lock_state, lock_values


async def async_setup_entry(
    hass: HomeAssistant, entry: ZhacConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_setup_platform_entities(hass, entry, async_add_entities, "lock", ZhacLock)


class ZhacLock(ZhacEntity, LockEntity):
    @property
    def is_locked(self) -> bool | None:
        return lock_state(self.spec, self.device.attrs)

    async def async_lock(self, **kwargs: Any) -> None:  # a code, if the user sends one, is not the hub's to check
        await self.async_command(checked(lock_values, self.spec, True))

    async def async_unlock(self, **kwargs: Any) -> None:
        await self.async_command(checked(lock_values, self.spec, False))
