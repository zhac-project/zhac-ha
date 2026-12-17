# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Setup and unload of an entry, the hub device, reauth, and the permit_join service."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
import voluptuous as vol
from fake_hub import HUB_MAC, FakeHub, device_row, until
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.zhac import async_remove_config_entry_device
from custom_components.zhac.const import CONF_TOKEN, DOMAIN

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")

SetupFn = Callable[[MockConfigEntry], Awaitable[None]]

IEEE_A = "0x00124B0001000001"
IEEE_B = "0x00124B0001000002"
HEX_A = "00124b0001000001"
HEX_B = "00124b0001000002"


def reauth_flows(hass: HomeAssistant) -> list[Any]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


async def test_setup_registers_hub_device(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HUB_MAC), config_entry.entry_id)
    assert device is not None
    assert device.manufacturer == "ZHAC"
    assert device.model == "wired"  # the hub's sku
    assert device.sw_version == "v2026121601"
    assert device.name == "zhac-test"
    assert device.configuration_url == f"http://{fake_hub.host}:{fake_hub.port}/"
    assert config_entry.runtime_data.info.mac == HUB_MAC


async def test_hub_device_model_falls_back_to_the_target_and_the_url_to_the_plain_host(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del fake_hub.status_data["sku"]
    monkeypatch.setattr("custom_components.zhac.DEFAULT_PORT", fake_hub.port)  # the port the hub serves on
    await setup_entry(config_entry)
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HUB_MAC), config_entry.entry_id)
    assert device is not None
    assert device.model == "esp32s31"
    assert device.configuration_url == f"http://{fake_hub.host}/"


async def test_setup_with_a_wrong_token_starts_reauth(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.token = "secret"  # the entry has ""
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert len(reauth_flows(hass)) == 1
    await until(lambda: fake_hub.client_count == 0)  # the failed start left no socket behind


async def test_setup_of_an_unreachable_hub_retries_later(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await fake_hub.stop()
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not reauth_flows(hass)
    await hass.config_entries.async_unload(config_entry.entry_id)  # cancels the retry timer


async def test_reauth_started_on_auth_failure(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    fast_reconnect: None,
) -> None:
    fake_hub.token = "secret"
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, CONF_TOKEN: "secret"})
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert not reauth_flows(hass)
    fake_hub.token = "rotated"  # the token changed while the hub was away
    await fake_hub.drop_clients()
    await until(lambda: reauth_flows(hass))
    assert len(reauth_flows(hass)) == 1
    assert not config_entry.runtime_data.connected


async def test_unload_stops_hub(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await setup_entry(config_entry)
    hub = config_entry.runtime_data
    assert hub.connected
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    assert not hub.connected
    await until(lambda: fake_hub.client_count == 0)


async def test_hub_stops_when_home_assistant_stops(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await setup_entry(config_entry)
    hub = config_entry.runtime_data
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()
    assert not hub.connected
    await until(lambda: fake_hub.client_count == 0)


async def test_reload_after_unload_starts_a_new_hub(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await setup_entry(config_entry)
    first = config_entry.runtime_data
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data is not first
    assert config_entry.runtime_data.connected
    assert not first.connected
    await until(lambda: fake_hub.client_count == 1)


async def test_removed_device_is_deleted_from_the_device_registry(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.devices[IEEE_B] = device_row(IEEE_B)
    await setup_entry(config_entry)
    registry = dr.async_get(hass)
    for ieee_hex in (HEX_A, HEX_B):  # what the platforms' entities register
        registry.async_get_or_create(config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, ieee_hex)})
    await fake_hub.push("device.removed", {"ieee": IEEE_A})
    await until(lambda: registry.async_get_device_by_identifier((DOMAIN, HEX_A), config_entry.entry_id) is None)
    assert registry.async_get_device_by_identifier((DOMAIN, HEX_B), config_entry.entry_id) is not None
    assert registry.async_get_device_by_identifier((DOMAIN, HUB_MAC), config_entry.entry_id) is not None


async def test_a_device_removed_while_home_assistant_was_away_is_deleted_at_setup(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, "Lamp")
    fake_hub.devices[IEEE_B] = device_row(IEEE_B, "Plug")
    await setup_entry(config_entry)
    devices, entities = dr.async_get(hass), er.async_get(hass)
    plug = devices.async_get_device_by_identifier((DOMAIN, HEX_B), config_entry.entry_id)
    assert plug is not None and er.async_entries_for_device(entities, plug.id)
    assert await hass.config_entries.async_unload(config_entry.entry_id)

    del fake_hub.devices[IEEE_B]  # removed on the hub while Home Assistant was away
    await setup_entry(config_entry)
    assert devices.async_get(plug.id) is None
    assert not er.async_entries_for_device(entities, plug.id, include_disabled_entities=True)
    assert devices.async_get_device_by_identifier((DOMAIN, HEX_A), config_entry.entry_id) is not None
    assert devices.async_get_device_by_identifier((DOMAIN, HUB_MAC), config_entry.entry_id) is not None


async def test_only_a_device_the_hub_no_longer_has_can_be_deleted(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, "Lamp")
    await setup_entry(config_entry)
    assert config_entry.supports_remove_device
    devices = dr.async_get(hass)
    lamp = devices.async_get_device_by_identifier((DOMAIN, HEX_A), config_entry.entry_id)
    hub_device = devices.async_get_device_by_identifier((DOMAIN, HUB_MAC), config_entry.entry_id)
    assert lamp is not None and hub_device is not None
    stale = devices.async_get_or_create(config_entry_id=config_entry.entry_id, identifiers={(DOMAIN, HEX_B)})

    assert await async_remove_config_entry_device(hass, config_entry, stale)  # not on the hub
    assert not await async_remove_config_entry_device(hass, config_entry, lamp)
    assert not await async_remove_config_entry_device(hass, config_entry, hub_device)

    # With the hub not loaded nothing tells what it has: a device comes back at the next setup if it is still there.
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert await async_remove_config_entry_device(hass, config_entry, lamp)
    assert not await async_remove_config_entry_device(hass, config_entry, hub_device)


async def test_permit_join_service_sends_duration(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await setup_entry(config_entry)
    await hass.services.async_call(DOMAIN, "permit_join", {"duration": 60}, blocking=True)
    assert fake_hub.calls == [("zigbee.permit_join", {"duration": 60})]
    await hass.services.async_call(DOMAIN, "permit_join", {"duration": 0}, blocking=True)
    assert fake_hub.calls[-1] == ("zigbee.permit_join", {"duration": 0})  # 0 closes the network


async def test_permit_join_service_defaults_to_254_seconds(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await setup_entry(config_entry)
    await hass.services.async_call(DOMAIN, "permit_join", {}, blocking=True)
    assert fake_hub.calls == [("zigbee.permit_join", {"duration": 254})]


@pytest.mark.parametrize("duration", [-1, 255, "soon"])
async def test_permit_join_service_refuses_a_duration_outside_0_to_254(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    duration: Any,
) -> None:
    await setup_entry(config_entry)
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, "permit_join", {"duration": duration}, blocking=True)
    assert fake_hub.calls == []


async def test_permit_join_service_targets_every_entry_or_the_one_given(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    unused_tcp_port_factory: Any,
) -> None:
    other_hub = FakeHub(unused_tcp_port_factory())
    other_hub.net_status_data["mac"] = "11:22:33:44:55:66"
    await other_hub.start()
    other_entry = MockConfigEntry(
        domain=DOMAIN,
        title="other",
        unique_id="11:22:33:44:55:66",
        data={CONF_HOST: other_hub.host, CONF_PORT: other_hub.port, CONF_TOKEN: ""},
    )
    try:
        await setup_entry(config_entry)
        await setup_entry(other_entry)
        await hass.services.async_call(DOMAIN, "permit_join", {"duration": 10}, blocking=True)
        assert fake_hub.calls == [("zigbee.permit_join", {"duration": 10})]
        assert other_hub.calls == [("zigbee.permit_join", {"duration": 10})]
        await hass.services.async_call(
            DOMAIN, "permit_join", {"duration": 20, "config_entry_id": other_entry.entry_id}, blocking=True
        )
        assert len(fake_hub.calls) == 1
        assert other_hub.calls[-1] == ("zigbee.permit_join", {"duration": 20})
        assert len(other_hub.calls) == 2
    finally:
        await hass.config_entries.async_unload(other_entry.entry_id)
        await other_hub.stop()


async def test_permit_join_service_with_no_entry_to_serve_raises(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await setup_entry(config_entry)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "permit_join", {"duration": 5, "config_entry_id": "no-such-entry"}, blocking=True
        )
    await hass.config_entries.async_unload(config_entry.entry_id)
    with pytest.raises(ServiceValidationError):  # a service that is called while nothing is loaded
        await hass.services.async_call(DOMAIN, "permit_join", {"duration": 5}, blocking=True)
    assert fake_hub.calls == []


async def test_permit_join_service_reports_a_hub_that_refuses(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await setup_entry(config_entry)
    fake_hub.error_cmds["zigbee.permit_join"] = "busy"
    with pytest.raises(HomeAssistantError, match="zhac-test"):
        await hass.services.async_call(DOMAIN, "permit_join", {"duration": 5}, blocking=True)
