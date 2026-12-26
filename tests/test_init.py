# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Setup and unload of an entry, the hub device, reauth, and the permit_join service."""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
import voluptuous as vol
from fake_hub import ALARM_IEEE, HUB_MAC, OTHER_MAC, FakeHub, device_row, until
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.zhac import async_remove_config_entry_device
from custom_components.zhac.const import CONF_TOKEN, DOMAIN

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")

SetupFn = Callable[[MockConfigEntry], Awaitable[None]]

IEEE_A = "0x00124B0001000001"
IEEE_B = "0x00124B0001000002"
HEX_A = "00124b0001000001"
HEX_B = "00124b0001000002"
IEEE_C = "0x00124B0001000003"
ALARM_HEX = "025a484143414c00"


def reauth_flows(hass: HomeAssistant) -> list[Any]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == SOURCE_REAUTH
    ]


def issue(hass: HomeAssistant, entry: MockConfigEntry) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, f"unsupported_api_{entry.entry_id}")


async def test_setup_registers_hub_device(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HUB_MAC), config_entry.entry_id)
    assert device is not None
    assert device.manufacturer == "ZHAC"
    assert device.model == "ZHAC hub (esp32s31)"  # the hub's target
    assert device.sw_version == "v2026121601"
    assert device.name == "zhac-test"
    assert device.configuration_url == f"http://{fake_hub.host}:{fake_hub.port}/"
    assert config_entry.runtime_data.info.mac == HUB_MAC


async def test_hub_without_a_status_reply_sets_up_and_its_url_is_the_plain_host(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_hub.error_cmds["status.get"] = "oom"
    monkeypatch.setattr("custom_components.zhac.DEFAULT_PORT", fake_hub.port)  # the port the hub serves on
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HUB_MAC), config_entry.entry_id)
    assert device is not None
    assert (device.model, device.sw_version) == ("ZHAC hub", None)  # target and firmware unknown
    assert device.configuration_url == f"http://{fake_hub.host}/"


async def test_hub_device_firmware_follows_each_snapshot(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn, fast_reconnect: None
) -> None:
    await setup_entry(config_entry)
    devices = dr.async_get(hass)
    fake_hub.status_data["fw"] = "v2026121801"  # an update, and the hub restarts
    await fake_hub.drop_clients()
    await until(
        lambda: (
            devices.async_get_device_by_identifier((DOMAIN, HUB_MAC), config_entry.entry_id).sw_version  # type: ignore[union-attr]
            == "v2026121801"
        )
    )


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


async def test_setup_against_a_future_api_creates_the_issue_and_does_not_retry(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.api_version = "2.0"
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR  # not SETUP_RETRY: no retry storm
    found = issue(hass, config_entry)
    assert found is not None
    assert found.translation_key == "unsupported_api"
    assert found.translation_placeholders == {"name": "zhac-test", "version": "2.0"}
    assert found.severity is ir.IssueSeverity.ERROR
    assert not found.is_fixable
    assert not reauth_flows(hass)
    await until(lambda: fake_hub.client_count == 0)


async def test_a_supported_api_on_a_later_setup_deletes_the_issue(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.api_version = "2.0"
    await setup_entry(config_entry)
    assert issue(hass, config_entry) is not None
    fake_hub.api_version = "1.3"  # the integration was updated, or the hub went back
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    assert issue(hass, config_entry) is None


async def test_removing_an_entry_drops_its_unsupported_api_issue(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.api_version = "2.0"
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert issue(hass, config_entry) is not None
    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert issue(hass, config_entry) is None


async def test_setup_against_a_hub_before_the_contract(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.api_version = None
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert issue(hass, config_entry) is None


async def test_hub_updated_to_a_future_api_shows_the_issue(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn, fast_reconnect: None
) -> None:
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert issue(hass, config_entry) is None
    fake_hub.api_version = "2.0"
    await fake_hub.drop_clients()
    await until(lambda: config_entry.state is ConfigEntryState.SETUP_ERROR)  # the reload ran setup, which failed
    found = issue(hass, config_entry)
    assert found is not None
    assert found.translation_placeholders == {"name": "zhac-test", "version": "2.0"}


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
    other_hub: tuple[FakeHub, MockConfigEntry],
) -> None:
    other, other_entry = other_hub
    await setup_entry(config_entry)
    await setup_entry(other_entry)
    await hass.services.async_call(DOMAIN, "permit_join", {"duration": 10}, blocking=True)
    assert fake_hub.calls == [("zigbee.permit_join", {"duration": 10})]
    assert other.calls == [("zigbee.permit_join", {"duration": 10})]
    await hass.services.async_call(
        DOMAIN, "permit_join", {"duration": 20, "config_entry_id": other_entry.entry_id}, blocking=True
    )
    assert len(fake_hub.calls) == 1
    assert other.calls[-1] == ("zigbee.permit_join", {"duration": 20})
    assert len(other.calls) == 2


async def test_two_hubs_each_get_their_own_alarm_and_a_zigbee_device_keeps_its_ids(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    other_hub: tuple[FakeHub, MockConfigEntry],
) -> None:
    other, other_entry = other_hub
    for hub in (fake_hub, other):  # the hub's own Alarm: the same IEEE on every hub
        hub.devices[ALARM_IEEE] = device_row(ALARM_IEEE, "Alarm", vendor="ZHAC", model="Alarm", local=True)
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, "Lamp")
    await setup_entry(config_entry)
    await setup_entry(other_entry)

    devices, entities = dr.async_get(hass), er.async_get(hass)
    for entry, mac in ((config_entry, HUB_MAC), (other_entry, OTHER_MAC)):
        alarm = devices.async_get_device_by_identifier((DOMAIN, f"{mac}_{ALARM_HEX}"), entry.entry_id)
        assert alarm is not None
        assert alarm.connections == set()  # no Zigbee device
        entity_id = entities.async_get_entity_id("switch", DOMAIN, f"{mac}_{ALARM_HEX}_state")
        assert entity_id is not None
        assert entities.async_get(entity_id).device_id == alarm.id  # type: ignore[union-attr]
        assert hass.states.get(entity_id).state == "on"  # type: ignore[union-attr]
    # A Zigbee device keeps its IEEE as its id: moved to another hub, it stays the same device.
    lamp = devices.async_get_device_by_identifier((DOMAIN, HEX_A), config_entry.entry_id)
    assert lamp is not None and lamp.connections == {("zigbee", "00:12:4b:00:01:00:00:01")}
    assert entities.async_get_entity_id("switch", DOMAIN, f"{HEX_A}_state") is not None


async def test_a_zigbee_device_on_two_hubs_keeps_its_entity_when_the_other_hub_drops_it(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    other_hub: tuple[FakeHub, MockConfigEntry],
) -> None:
    other, other_entry = other_hub
    for hub in (fake_hub, other):  # a device that moved, while the hub it left still lists it
        hub.devices[IEEE_A] = device_row(IEEE_A, "Lamp")
    await setup_entry(config_entry)
    await setup_entry(other_entry)  # the same unique id: Home Assistant keeps the first hub's entity
    entities = er.async_get(hass)
    entity_id = entities.async_get_entity_id("switch", DOMAIN, f"{HEX_A}_state")
    assert entity_id is not None
    assert entities.async_get(entity_id).config_entry_id == config_entry.entry_id  # type: ignore[union-attr]

    await other.push("device.removed", {"ieee": IEEE_A})
    await until(lambda: HEX_A not in other_entry.runtime_data.devices)
    await hass.async_block_till_done()
    assert entities.async_get(entity_id) is not None  # not the other hub's to remove
    assert hass.states.get(entity_id).state == "on"  # type: ignore[union-attr]


async def test_snapshot_from_another_hub_is_refused(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    fast_reconnect: None,
) -> None:
    """Another hub answering at the entry's address must not re-scope or delete the first hub's devices."""
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, "Lamp")
    fake_hub.devices[IEEE_B] = device_row(IEEE_B, "Plug")
    await setup_entry(config_entry)
    hub, devices, entities = config_entry.runtime_data, dr.async_get(hass), er.async_get(hass)
    lamp = entities.async_get_entity_id("switch", DOMAIN, f"{HEX_A}_state")
    assert lamp is not None
    entities.async_update_entity(lamp, name="Kitchen")  # what the user made of it
    before = {device.id for device in dr.async_entries_for_config_entry(devices, config_entry.entry_id)}

    # The hub goes, and another one (other MAC, other devices, its own Alarm) answers at the same address.
    right_mac, right_devices = fake_hub.net_status_data["mac"], fake_hub.devices
    fake_hub.net_status_data = {**fake_hub.net_status_data, "mac": OTHER_MAC}
    fake_hub.devices = {
        IEEE_C: device_row(IEEE_C, "Siren"),
        ALARM_IEEE: device_row(ALARM_IEEE, "Alarm", vendor="ZHAC", model="Alarm", local=True),
    }
    reads = fake_hub.net_status_reads
    await fake_hub.drop_clients()
    await until(lambda: fake_hub.net_status_reads >= reads + 2)  # it asks again and again, with the back-off
    await hass.async_block_till_done()

    assert not hub.connected
    assert set(hub.devices) == {HEX_A, HEX_B}  # nothing of the other hub was taken in
    assert {d.id for d in dr.async_entries_for_config_entry(devices, config_entry.entry_id)} == before
    assert entities.async_get(lamp).name == "Kitchen"  # type: ignore[union-attr]
    assert hass.states.get(lamp).state == "unavailable"  # type: ignore[union-attr]

    # The right hub comes back: the link is taken up again.
    fake_hub.net_status_data = {**fake_hub.net_status_data, "mac": right_mac}
    fake_hub.devices = right_devices
    await until(lambda: hub.connected)
    await until(lambda: hass.states.get(lamp).state == "on")  # type: ignore[union-attr]
    assert {d.id for d in dr.async_entries_for_config_entry(devices, config_entry.entry_id)} == before


async def test_setup_against_another_hub_retries_later(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.net_status_data["mac"] = OTHER_MAC  # the entry is for HUB_MAC
    await setup_entry(config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY
    assert not reauth_flows(hass)
    await hass.config_entries.async_unload(config_entry.entry_id)  # cancels the retry timer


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
