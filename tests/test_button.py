# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The hub's Identify button (button.py): offered by the hub's `identify` flag, pressed through `hub.identify`."""

from collections.abc import Awaitable, Callable

import pytest
from fake_hub import HUB_MAC, FakeHub, until
from homeassistant.components.button import ButtonDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.zhac.const import DOMAIN

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")

SetupFn = Callable[[MockConfigEntry], Awaitable[None]]


def identify_button(hass: HomeAssistant) -> str | None:
    return er.async_get(hass).async_get_entity_id("button", DOMAIN, f"{HUB_MAC}_identify")


async def test_identify_button_on_the_hub_device_when_the_hub_offers_it(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.status_data["identify"] = True
    await setup_entry(config_entry)
    eid = identify_button(hass)
    assert eid is not None
    entry = er.async_get(hass).async_get(eid)
    assert entry is not None
    assert entry.original_device_class is ButtonDeviceClass.IDENTIFY
    assert entry.entity_category is EntityCategory.CONFIG
    hub_device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HUB_MAC), config_entry.entry_id)
    assert hub_device is not None
    assert entry.device_id == hub_device.id


@pytest.mark.parametrize("flag", [None, False, "yes"])
async def test_no_identify_button_without_the_flag(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn, flag: object
) -> None:
    if flag is not None:
        fake_hub.status_data["identify"] = flag  # only a true boolean counts
    await setup_entry(config_entry)
    assert identify_button(hass) is None


async def test_press_sends_hub_identify(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.status_data["identify"] = True
    await setup_entry(config_entry)
    eid = identify_button(hass)
    assert eid is not None
    await hass.services.async_call("button", "press", {"entity_id": eid}, blocking=True)
    assert fake_hub.calls == [("hub.identify", {})]


async def test_press_refused_raises_home_assistant_error_with_the_hub_text(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.status_data["identify"] = True
    await setup_entry(config_entry)
    eid = identify_button(hass)
    assert eid is not None
    fake_hub.error_cmds["hub.identify"] = "muted"
    with pytest.raises(HomeAssistantError, match="muted"):
        await hass.services.async_call("button", "press", {"entity_id": eid}, blocking=True)


async def test_button_unavailable_while_the_hub_is_away(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    fast_reconnect: None,
) -> None:
    fake_hub.status_data["identify"] = True
    await setup_entry(config_entry)
    eid = identify_button(hass)
    assert eid is not None
    hub = config_entry.runtime_data
    assert hass.states.get(eid).state != "unavailable"  # type: ignore[union-attr]
    fake_hub.silent_cmds.add("status.get")  # the hub is back at once, but its snapshot never ends
    await fake_hub.drop_clients()
    await until(lambda: not hub.connected)
    assert hass.states.get(eid).state == "unavailable"  # type: ignore[union-attr]
    fake_hub.silent_cmds.clear()
    await until(lambda: hub.connected)
    await until(lambda: hass.states.get(eid).state != "unavailable")  # type: ignore[union-attr]
