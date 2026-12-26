# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""ZhacEntity, the base of every platform's entities, through a test-only subclass."""

import dataclasses
from collections.abc import Awaitable, Callable
from unittest.mock import patch

import pytest
from fake_hub import FakeHub, device_row, until
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockEntityPlatform

from custom_components.zhac.const import DOMAIN
from custom_components.zhac.entity import ZhacEntity
from custom_components.zhac.hub import ZhacDevice, ZhacHub
from custom_components.zhac.mapping import EntitySpec

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")

IEEE_A = "0x00124B0001000001"
HEX_A = "00124b0001000001"

SetupFn = Callable[[MockConfigEntry], Awaitable[None]]


class ProbeEntity(ZhacEntity):
    """What a platform adds to ZhacEntity: a state."""

    @property
    def state(self) -> str:
        return str(self.device.attrs.get("state"))


async def add_probe(
    hass: HomeAssistant, config_entry: MockConfigEntry, spec: EntitySpec | None = None
) -> tuple[ProbeEntity, ZhacHub, ZhacDevice]:
    hub: ZhacHub = config_entry.runtime_data
    device = hub.devices[HEX_A]
    entity = ProbeEntity(hub, device, spec or device.specs[0])
    platform = MockEntityPlatform(hass, domain="sensor", platform_name=DOMAIN)
    platform.config_entry = config_entry
    await platform.async_add_entities([entity])
    return entity, hub, device


@pytest.fixture
async def lamp(fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn) -> MockConfigEntry:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, "Lamp")
    await setup_entry(config_entry)
    return config_entry


async def test_identity_and_device_info(hass: HomeAssistant, lamp: MockConfigEntry) -> None:
    entity, hub, device = await add_probe(hass, lamp)
    assert entity.unique_id == f"{HEX_A}_state"
    assert entity.has_entity_name
    assert not entity.should_poll
    registered = er.async_get(hass).async_get(entity.entity_id)
    assert registered is not None
    assert registered.unique_id == f"{HEX_A}_state"
    assert registered.entity_category is None
    ha_device = dr.async_get(hass).async_get(registered.device_id or "")
    assert ha_device is not None
    assert ha_device.identifiers == {(DOMAIN, HEX_A)}
    assert ha_device.connections == {("zigbee", "00:12:4b:00:01:00:00:01")}
    assert ha_device.name == "Lamp"
    assert ha_device.manufacturer == "IKEA"
    assert ha_device.model == "LED1545G12"
    hub_device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, hub.info.mac), lamp.entry_id)
    assert hub_device is not None
    assert ha_device.via_device_id == hub_device.id
    assert device.name == "Lamp"


async def test_a_named_spec_is_a_part_of_the_device_and_its_category_carries_over(
    hass: HomeAssistant, lamp: MockConfigEntry
) -> None:
    device = lamp.runtime_data.devices[HEX_A]
    spec = dataclasses.replace(device.specs[0], key="link", name="Link quality", entity_category="diagnostic")
    entity, _, _ = await add_probe(hass, lamp, spec)
    assert entity.unique_id == f"{HEX_A}_link"
    assert entity.name == "Link quality"
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    assert entity.entity_id == "sensor.lamp_link_quality"


async def test_state_follows_the_hub_pushes(hass: HomeAssistant, fake_hub: FakeHub, lamp: MockConfigEntry) -> None:
    entity, _, _ = await add_probe(hass, lamp)
    assert hass.states.get(entity.entity_id).state == "True"  # type: ignore[union-attr]
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "state", "value": False})
    await until(lambda: hass.states.get(entity.entity_id).state == "False")  # type: ignore[union-attr]


async def test_available_while_the_hub_is_linked_and_the_device_is_not_offline(
    hass: HomeAssistant, fake_hub: FakeHub, lamp: MockConfigEntry, fast_reconnect: None
) -> None:
    entity, hub, device = await add_probe(hass, lamp)
    assert entity.available

    await fake_hub.push("attr.bulk", [{"ieee": IEEE_A, "offline": True}])
    await until(lambda: hass.states.get(entity.entity_id).state == "unavailable")  # type: ignore[union-attr]
    assert device.offline
    await fake_hub.push("attr.bulk", [{"ieee": IEEE_A, "offline": False}])
    await until(lambda: hass.states.get(entity.entity_id).state == "True")  # type: ignore[union-attr]

    fake_hub.silent_cmds.add("status.get")  # the hub is back at once, but its snapshot never ends
    await fake_hub.drop_clients()
    await until(lambda: not hub.connected)
    assert hass.states.get(entity.entity_id).state == "unavailable"  # type: ignore[union-attr]
    fake_hub.silent_cmds.clear()
    await until(lambda: hub.connected)
    await until(lambda: hass.states.get(entity.entity_id).state == "True")  # type: ignore[union-attr]


async def test_removing_the_entity_unsubscribes_it(
    hass: HomeAssistant, fake_hub: FakeHub, lamp: MockConfigEntry
) -> None:
    with patch.object(ProbeEntity, "async_write_ha_state") as write:  # seen by what the entity subscribes with
        entity, hub, _ = await add_probe(hass, lamp)
        written = write.call_count
        await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "state", "value": False})
        await until(lambda: write.call_count > written)
        await entity.async_remove()
        written = write.call_count
        await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "state", "value": True})
        await until(lambda: hub.devices[HEX_A].attrs["state"] is True)
        await fake_hub.push("attr.bulk", [{"ieee": IEEE_A, "offline": True}])
        await until(lambda: hub.devices[HEX_A].offline)
        await hass.async_block_till_done()
        assert write.call_count == written
    assert hass.states.get(entity.entity_id).state == "unavailable"  # type: ignore[union-attr]  # restored, not live
