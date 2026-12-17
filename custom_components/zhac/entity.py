# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The base of every ZHAC entity (one spec of one device, kept current by the hub's pushes), and the one setup every
platform shares: entities for the hub's devices, kept in step as devices come, go and are read again."""

import logging
from collections.abc import Callable
from typing import Any

from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_ZIGBEE, DeviceInfo, async_get_device_id_by_identifier
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import ZhacConfigEntry
from .api import HubError
from .const import DOMAIN
from .hub import ZhacDevice, ZhacHub
from .mapping import EntitySpec

_LOGGER = logging.getLogger(__name__)


def unique_id(identity: str, key: str) -> str:
    """`identity`: the device's, ZhacHub.identity."""
    return f"{identity}_{key}"


def _colon_ieee(ieee_hex: str) -> str:
    return ":".join(ieee_hex[i : i + 2] for i in range(0, len(ieee_hex), 2))


def checked(build: Callable[..., dict[str, Any]], *args: Any, **kwargs: Any) -> dict[str, Any]:
    """The values a values.py function makes for a command; its ValueError is the caller's bad input, refused here."""
    try:
        return build(*args, **kwargs)
    except ValueError as err:
        raise ServiceValidationError(str(err)) from err


class ZhacEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: ZhacHub, device: ZhacDevice, spec: EntitySpec) -> None:
        self.hub = hub
        self.device = device  # the hub updates this object in place
        self.spec = spec  # replaced by the platform setup when the hub reads the device again
        self._attr_unique_id = unique_id(hub.identity(device), spec.key)
        self._attr_name = spec.name  # None: the device's main entity, named like the device
        self._attr_entity_category = EntityCategory(spec.entity_category) if spec.entity_category else None

    @property
    def device_info(self) -> DeviceInfo:
        entry = self.platform.config_entry  # the platform is set before this is read, and the hub device exists
        assert entry is not None
        assert self.hub.info is not None
        return DeviceInfo(
            identifiers={(DOMAIN, self.hub.identity(self.device))},
            # The hub's own devices are no Zigbee devices.
            connections=set() if self.device.local else {(CONNECTION_ZIGBEE, _colon_ieee(self.device.ieee_hex))},
            name=self.device.name,
            manufacturer=self.device.vendor,
            model=self.device.model,
            via_device_id=async_get_device_id_by_identifier(
                self.hass, (DOMAIN, self.hub.info.mac), config_entry_id=entry.entry_id
            ),
        )

    @property
    def available(self) -> bool:
        return self.hub.connected and not self.device.offline

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.hub.add_state_listener(self.device.ieee_hex, self.async_write_ha_state))
        self.async_on_remove(self.hub.add_availability_listener(self.async_write_ha_state))

    async def async_command(self, values: dict[str, Any]) -> None:
        """Write attrs through the hub. The state follows the hub's report, never this call.

        A write the hub queued for a sleepy device changes nothing here either: it is reported once the device has it.
        Nothing to write (a heater told to heat) is no call.
        """
        if not values:
            return
        try:
            applied = await self.hub.async_set(self.device.ieee_hex, values)
        except HubError as err:  # the hub's own refusal text, or the link's
            raise HomeAssistantError(str(err)) from err
        if not applied:
            _LOGGER.debug("%s: the hub queued %s until the device wakes", self.entity_id, values)


type EntityFactory = Callable[[ZhacHub, ZhacDevice, EntitySpec], ZhacEntity]


@callback
def async_setup_platform_entities(
    hass: HomeAssistant,
    entry: ZhacConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    platform: str,
    factory: EntityFactory,
) -> None:
    """Add the entities of every spec of `platform`, and keep them in step with the hub.

    A device that is added gets its entities; one that is read again (a reconnect) gets entities for specs it did not
    have, loses those whose spec is gone (also from the entity registry), and the others stay, on the new spec; one
    that is removed loses all of them. A spec whose unique id an earlier spec of the device took is skipped.
    """
    hub = entry.runtime_data
    registry = er.async_get(hass)
    live: dict[str, dict[str, ZhacEntity]] = {}  # ieee_hex -> unique_id -> its entity

    def reconcile(ieee_hex: str) -> list[ZhacEntity]:
        """Make the entities of one device match its specs now; the entities to add."""
        device = hub.devices.get(ieee_hex)
        wanted: dict[str, EntitySpec] = {}
        for spec in device.specs if device else ():
            if spec.platform != platform:
                continue
            if (uid := unique_id(hub.identity(device), spec.key)) in wanted:
                _LOGGER.warning("%s: a second %s entity has the unique id %s, skipped", entry.title, platform, uid)
                continue
            wanted[uid] = spec
        mine = live.setdefault(ieee_hex, {})
        for uid in [uid for uid in mine if uid not in wanted]:
            del mine[uid]
            entity_id = registry.async_get_entity_id(platform, DOMAIN, uid)
            # Only this entry's: a Zigbee device that moved keeps its unique ids, its entities may be another hub's.
            if entity_id and (found := registry.async_get(entity_id)) and found.config_entry_id == entry.entry_id:
                registry.async_remove(entity_id)  # the entity removes itself when its registry entry goes
        new: list[ZhacEntity] = []
        for uid, spec in wanted.items():
            if (entity := mine.get(uid)) is not None:
                entity.spec = spec
            else:
                assert device is not None  # `wanted` is empty without one
                mine[uid] = entity = factory(hub, device, spec)
                new.append(entity)
        if not mine:
            del live[ieee_hex]
        return new

    @callback
    def device_changed(_kind: str, ieee_hex: str) -> None:
        if new := reconcile(ieee_hex):
            async_add_entities(new)

    entry.async_on_unload(hub.add_device_listener(device_changed))
    async_add_entities([entity for ieee_hex in list(hub.devices) for entity in reconcile(ieee_hex)])
