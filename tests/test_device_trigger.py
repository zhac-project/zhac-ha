# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Device triggers: one "action" per press a remote lists, fired by the hub's pushes."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from fake_hub import HUB_IO_IEEE, OTHER_MAC, FakeHub, device_row, until
from homeassistant.components.device_automation import DeviceAutomationType, async_get_device_automations
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events, async_mock_service

from custom_components.zhac.const import DOMAIN, EVENT_ACTION

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")

SetupFn = Callable[[MockConfigEntry], Awaitable[None]]

IEEE_A = "0x00124B0001000001"
HEX_A = "00124b0001000001"


def device_id_of(hass: HomeAssistant, config_entry: MockConfigEntry) -> str:
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HEX_A), config_entry.entry_id)
    assert device is not None
    return device.id


async def zhac_triggers(hass: HomeAssistant, device_id: str) -> list[dict[str, Any]]:
    found = await async_get_device_automations(hass, DeviceAutomationType.TRIGGER, [device_id])
    return [trigger for trigger in found.get(device_id, []) if trigger["domain"] == DOMAIN]


async def test_device_trigger_list_and_fire(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(
        IEEE_A,
        "Remote",
        exposes=[
            {"name": "action", "type": "enum", "access": 1, "values": ["single", "double", "1_long press"]},
            {"name": "battery", "type": "numeric", "access": 1, "unit": "%"},
        ],
        attrs={"action": "", "battery": 90},
    )
    await setup_entry(config_entry)
    device_id = device_id_of(hass, config_entry)

    assert await zhac_triggers(hass, device_id) == [
        {
            "platform": "device",
            "domain": DOMAIN,
            "device_id": device_id,
            "type": "action",
            "subtype": subtype,
            "metadata": {},  # added by Home Assistant
        }
        for subtype in ("single", "double", "1_long press")
    ]

    calls = async_mock_service(hass, "test", "automation")
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "triggers": {
                    "trigger": "device",
                    "domain": DOMAIN,
                    "device_id": device_id,
                    "type": "action",
                    "subtype": "single",
                },
                "actions": {"action": "test.automation", "data": {"seen": "single"}},
            }
        },
    )
    await hass.async_block_till_done()

    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "single"})
    await until(lambda: len(calls) == 1)
    assert calls[0].data == {"seen": "single"}
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "double"})  # another press
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": ""})  # the press is over
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "single"})  # again, as a new press
    await until(lambda: len(calls) == 2)
    await hass.async_block_till_done()
    assert len(calls) == 2


async def test_trigger_of_another_device_does_not_fire(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    other = "0x00124B0001000002"
    for ieee, name in ((IEEE_A, "Remote"), (other, "Other remote")):
        fake_hub.devices[ieee] = device_row(
            ieee,
            name,
            exposes=[{"name": "action", "type": "enum", "access": 1, "values": ["single"]}],
            attrs={"action": ""},
        )
    await setup_entry(config_entry)
    calls = async_mock_service(hass, "test", "automation")
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "triggers": {
                    "trigger": "device",
                    "domain": DOMAIN,
                    "device_id": device_id_of(hass, config_entry),
                    "type": "action",
                    "subtype": "single",
                },
                "actions": {"action": "test.automation"},
            }
        },
    )
    await fake_hub.push("attr.changed", {"ieee": other, "key": "action", "value": "single"})
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "single"})
    await until(lambda: len(calls) == 1)
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_presses_of_the_hubs_own_device_on_two_hubs(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    other_hub: tuple[FakeHub, MockConfigEntry],
) -> None:
    other, other_entry = other_hub
    for hub, press in ((fake_hub, "single"), (other, "double")):  # Hub I/O: the same IEEE on every hub
        hub.devices[HUB_IO_IEEE] = device_row(
            HUB_IO_IEEE,
            "Hub I/O",
            local=True,
            exposes=[{"name": "action", "type": "enum", "access": 1, "values": [press]}],
            attrs={"action": ""},
        )
    await setup_entry(config_entry)
    await setup_entry(other_entry)
    io = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{OTHER_MAC}_{HUB_IO_IEEE[2:].lower()}"), other_entry.entry_id
    )
    assert io is not None
    assert [trigger["subtype"] for trigger in await zhac_triggers(hass, io.id)] == ["double"]  # its own hub's

    presses = async_capture_events(hass, EVENT_ACTION)
    await other.push("attr.changed", {"ieee": HUB_IO_IEEE, "key": "action", "value": "double"})
    await until(lambda: presses)
    assert presses[0].data["device_id"] == io.id


async def test_no_device_triggers_for_a_device_without_buttons(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(
        IEEE_A,
        "Plug",
        exposes=[{"name": "state", "type": "binary", "access": 7}],
        attrs={"state": True},
    )
    await setup_entry(config_entry)
    assert await zhac_triggers(hass, device_id_of(hass, config_entry)) == []
    hub_device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, config_entry.runtime_data.info.mac), config_entry.entry_id
    )
    assert hub_device is not None
    assert await zhac_triggers(hass, hub_device.id) == []  # the hub itself has none
