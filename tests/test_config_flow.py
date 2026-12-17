# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The config flow: user, zeroconf and reauth, against the fake hub."""

import asyncio
from ipaddress import ip_address
from typing import Any

import pytest
from fake_hub import FakeHub, until
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.zhac import config_flow
from custom_components.zhac.const import CONF_TOKEN, DOMAIN

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")


@pytest.fixture(autouse=True)
def fast_pair(monkeypatch: pytest.MonkeyPatch) -> None:
    """The wait between two looks at the hub's answer, in milliseconds."""
    monkeypatch.setattr(config_flow, "PAIR_POLL_S", 0.01)


def zeroconf_info(fake_hub: FakeHub, properties: dict[str, Any] | None = None) -> ZeroconfServiceInfo:
    """What the hub advertises: `_http._tcp`, instance "ZHAC wired gateway", TXT zhac=1 and path=/."""
    return ZeroconfServiceInfo(
        ip_address=ip_address(fake_hub.host),
        ip_addresses=[ip_address(fake_hub.host)],
        port=fake_hub.port,
        hostname="zhac.local.",
        type="_http._tcp.local.",
        name="ZHAC wired gateway._http._tcp.local.",
        properties={"zhac": "1", "path": "/"} if properties is None else properties,
    )


async def start_user_flow(hass: HomeAssistant) -> str:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result["flow_id"]


async def test_user_flow_creates_entry(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: "a-token"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "zhac-test"  # the hub's hostname
    assert result["data"] == {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: "a-token"}
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"  # the hub's MAC


async def test_user_flow_token_is_optional_and_title_falls_back_to_the_host(
    hass: HomeAssistant, fake_hub: FakeHub
) -> None:
    del fake_hub.net_status_data["hostname"]
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: f" {fake_hub.host} ", CONF_PORT: fake_hub.port}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == fake_hub.host
    assert result["data"] == {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}


async def test_user_flow_cannot_connect(hass: HomeAssistant, fake_hub: FakeHub, unused_tcp_port_factory: Any) -> None:
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: unused_tcp_port_factory(), CONF_TOKEN: ""}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}
    fake_hub.error_cmds["net.status"] = "boom"  # a hub that answers, but not with what a ZHAC hub says
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    assert result["errors"] == {"base": "cannot_connect"}
    del fake_hub.error_cmds["net.status"]  # the form stays open: the next try works
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_invalid_auth(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: " secret\n"},  # pasted
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_TOKEN] == "secret"


async def test_user_flow_already_configured_updates_host(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, CONF_HOST: "10.0.0.9"})
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_HOST] == fake_hub.host
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_zeroconf_flow_confirms_and_creates(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=zeroconf_info(fake_hub)
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert result["description_placeholders"] == {"name": "zhac-test"}
    assert CONF_TOKEN not in result["data_schema"].schema  # sign-in is off: nothing to ask
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "zhac-test"
    assert result["data"] == {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"


async def test_zeroconf_asks_for_the_token_when_sign_in_is_on(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=zeroconf_info(fake_hub)
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert CONF_TOKEN in result["data_schema"].schema
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: " secret "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_TOKEN] == "secret"
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"


async def test_zeroconf_confirm_asks_for_the_token_when_sign_in_turned_on_meanwhile(
    hass: HomeAssistant, fake_hub: FakeHub
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=zeroconf_info(fake_hub)
    )
    assert CONF_TOKEN not in result["data_schema"].schema
    fake_hub.token = "secret"  # sign-in turned on before the user confirmed
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.MENU  # no token typed: the button or the token, not a dead end
    assert result["step_id"] == "auth_method"
    assert result["menu_options"] == ["pair", "token"]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": "token"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "secret"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_TOKEN] == "secret"


async def test_user_flow_is_not_aborted_by_a_pending_discovery(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    discovered = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=zeroconf_info(fake_hub)
    )
    assert discovered["step_id"] == "zeroconf_confirm"  # the discovery card waits, holding the hub's MAC
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)  # the card went with it


async def test_zeroconf_already_configured_updates_host(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, CONF_HOST: "10.0.0.9"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=zeroconf_info(fake_hub)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert config_entry.data[CONF_HOST] == fake_hub.host
    assert config_entry.data[CONF_PORT] == fake_hub.port


async def test_zeroconf_of_something_that_is_not_zhac_aborts(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=zeroconf_info(fake_hub, {"path": "/"})
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_zhac_device"


async def test_zeroconf_of_a_hub_that_is_not_there_aborts(
    hass: HomeAssistant, fake_hub: FakeHub, unused_tcp_port_factory: Any
) -> None:
    info = zeroconf_info(fake_hub)
    info.port = unused_tcp_port_factory()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_ZEROCONF}, data=info)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "cannot_connect"


async def test_reauth_flow_updates_token(hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry) -> None:
    fake_hub.token = "new-token"
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "\tnew-token "})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_TOKEN] == "new-token"
    assert config_entry.data[CONF_HOST] == fake_hub.host
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED  # reloaded with the new token


async def test_reauth_flow_of_a_hub_that_is_not_there_keeps_the_form(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry
) -> None:
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    await fake_hub.stop()
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "x"})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_reauth_flow_aborts_when_the_address_now_belongs_to_another_hub(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry
) -> None:
    fake_hub.net_status_data["mac"] = "11:22:33:44:55:66"  # DHCP gave the entry's address to another hub
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "x"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_hub"
    assert config_entry.data[CONF_TOKEN] == ""


# -- the hub's button instead of the token -------------------------------------------------------------------------


async def press_button(hass: HomeAssistant, flow_id: str) -> Any:
    """Choose "Press the button on the hub" in the menu and let the flow run until it is done or stops."""
    result = await hass.config_entries.flow.async_configure(flow_id, {"next_step_id": "pair"})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    assert result["step_id"] == "pair"
    assert result["progress_action"] == "press_button"
    await hass.async_block_till_done()
    return await hass.config_entries.flow.async_configure(flow_id)


async def test_user_flow_without_token_on_a_signed_in_hub_offers_pair_or_token(
    hass: HomeAssistant, fake_hub: FakeHub
) -> None:
    fake_hub.token = "secret"
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "auth_method"
    assert result["menu_options"] == ["pair", "token"]
    # the token path is today's form
    result = await hass.config_entries.flow.async_configure(flow_id, {"next_step_id": "token"})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_TOKEN: "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_TOKEN: " secret "})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: "secret"}
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"
    assert fake_hub.pair_calls == []  # nothing was asked of the button


async def test_user_flow_with_a_wrong_token_still_says_invalid_auth(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: "wrong"}
    )
    assert result["type"] is FlowResultType.FORM  # a typed token that is refused is not "no token"
    assert result["errors"] == {"base": "invalid_auth"}


async def test_pair_flow_creates_entry_with_the_hub_token(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    fake_hub.pair_script = ["pending", "pending", "approved"]
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    result = await press_button(hass, flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "zhac-test"
    assert result["data"] == {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: "secret"}
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"
    assert fake_hub.pair_calls[0] == ("POST", {})
    assert len(fake_hub.pair_calls) == 4  # the ask and three looks


async def test_pair_flow_expired_aborts(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    fake_hub.pair_script = ["pending", "expired"]
    flow_id = await start_user_flow(hass)
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    result = await press_button(hass, flow_id)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "pair_expired"
    assert not hass.config_entries.async_entries(DOMAIN)


async def sign_in_hub_menu(hass: HomeAssistant, fake_hub: FakeHub) -> str:
    """The user flow on a hub with sign-in on and no token typed; the flow id of its menu."""
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    assert result["type"] is FlowResultType.MENU
    return flow_id


async def test_user_flow_hub_without_a_button_goes_straight_to_the_token_form(
    hass: HomeAssistant, fake_hub: FakeHub
) -> None:
    fake_hub.token = "secret"
    fake_hub.pair_button = False  # the public status says so: no menu with a button that is not there
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    assert not result["errors"]
    assert fake_hub.pair_calls == []
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_TOKEN: "secret"})
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_on_a_firmware_from_before_pairing_goes_straight_to_the_token_form(
    hass: HomeAssistant, fake_hub: FakeHub
) -> None:
    fake_hub.token = "secret"
    fake_hub.pair_routes = False  # its status has no pair_button, and the pairing routes are not there
    flow_id = await start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    assert not result["errors"]
    assert fake_hub.pair_calls == []


@pytest.mark.parametrize("status", [501, 405, 404])
async def test_pair_flow_a_hub_that_cannot_pair_falls_back_to_the_token_form(
    hass: HomeAssistant, fake_hub: FakeHub, status: int
) -> None:
    fake_hub.token = "secret"
    fake_hub.pair_refusal = (status, "no_button")  # the status said there was a button; the ask finds none
    flow_id = await sign_in_hub_menu(hass, fake_hub)
    result = await press_button(hass, flow_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    assert result["errors"] == {"base": "no_button"}
    result = await hass.config_entries.flow.async_configure(flow_id, {CONF_TOKEN: "secret"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_TOKEN] == "secret"


async def test_pair_flow_a_busy_hub_says_another_device_is_waiting(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    fake_hub.pair_busy = True  # someone else's request holds the hub's one slot, and its LED blinks
    flow_id = await sign_in_hub_menu(hass, fake_hub)
    result = await press_button(hass, flow_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    assert result["errors"] == {"base": "pair_busy"}  # not "couldn't connect": the owner must not press the button


@pytest.mark.parametrize(("status", "error"), [(429, "too_many_attempts"), (403, "cross_site")])
async def test_pair_flow_a_refusing_hub_has_its_own_error(
    hass: HomeAssistant, fake_hub: FakeHub, status: int, error: str
) -> None:
    fake_hub.token = "secret"
    fake_hub.pair_refusal = (status, error)
    flow_id = await sign_in_hub_menu(hass, fake_hub)
    result = await press_button(hass, flow_id)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}


async def test_pair_flow_a_lockout_while_waiting_has_its_own_error(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    fake_hub.pair_script = ["pending"]
    fake_hub.pair_poll_refusal = (429, "too_many_attempts")  # failures of others from this address
    flow_id = await sign_in_hub_menu(hass, fake_hub)
    result = await press_button(hass, flow_id)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "too_many_attempts"}


async def test_pair_flow_an_unreachable_hub_is_cannot_connect(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    flow_id = await sign_in_hub_menu(hass, fake_hub)
    await fake_hub.stop()
    result = await press_button(hass, flow_id)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_the_menu_costs_no_refused_sign_in(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    """Each refused sign-in counts toward the hub's lockout of this address (5 in a minute): the menu must not try."""
    fake_hub.token = "secret"
    await sign_in_hub_menu(hass, fake_hub)  # the user step
    assert fake_hub.refused_sign_ins == []
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=zeroconf_info(fake_hub)
    )
    assert result["step_id"] == "zeroconf_confirm"  # the discovery found sign-in on
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: ""})
    assert result["type"] is FlowResultType.MENU
    assert fake_hub.refused_sign_ins == []  # nor did the discovery card, which asked the status first


async def test_reauth_on_a_hub_without_a_button_goes_to_the_token_form_without_a_refused_sign_in(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry
) -> None:
    fake_hub.token = "new-token"
    fake_hub.pair_button = False
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: ""})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "token"
    assert fake_hub.refused_sign_ins == []
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: "new-token"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_TOKEN] == "new-token"


async def test_pair_flow_closed_while_waiting_cancels_the_wait(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    fake_hub.pair_script = ["pending"]
    flow_id = await start_user_flow(hass)
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    result = await hass.config_entries.flow.async_configure(flow_id, {"next_step_id": "pair"})
    assert result["type"] is FlowResultType.SHOW_PROGRESS
    await until(lambda: len(fake_hub.pair_calls) >= 3)  # it is polling
    hass.config_entries.flow.async_abort(flow_id)  # the dialog was closed
    await hass.async_block_till_done()
    polls = len(fake_hub.pair_calls)
    await asyncio.sleep(0.1)  # ten poll intervals
    assert len(fake_hub.pair_calls) == polls  # no task is left polling the hub


async def test_reauth_pair_updates_the_token(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry
) -> None:
    fake_hub.token = "new-token"
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: ""})
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["pair", "token"]
    result = await press_button(hass, result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_TOKEN] == "new-token"
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED


async def test_reauth_pair_of_another_hub_aborts(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry
) -> None:
    fake_hub.token = "new-token"
    fake_hub.net_status_data["mac"] = "11:22:33:44:55:66"  # DHCP gave the entry's address to another hub
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: ""})
    result = await press_button(hass, result["flow_id"])
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_hub"
    assert config_entry.data[CONF_TOKEN] == ""


async def test_zeroconf_confirm_offers_pair(hass: HomeAssistant, fake_hub: FakeHub) -> None:
    fake_hub.token = "secret"
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_ZEROCONF}, data=zeroconf_info(fake_hub)
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "zeroconf_confirm"
    assert CONF_TOKEN in result["data_schema"].schema
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_TOKEN: ""})  # no token typed
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["pair", "token"]
    result = await press_button(hass, result["flow_id"])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: "secret"}
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"


async def test_pair_with_sign_in_turned_off_meanwhile_creates_an_entry_without_a_token(
    hass: HomeAssistant, fake_hub: FakeHub
) -> None:
    fake_hub.token = "secret"
    flow_id = await start_user_flow(hass)
    await hass.config_entries.flow.async_configure(
        flow_id, {CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""}
    )
    fake_hub.token = None  # the owner turned sign-in off: "nothing to pair" is an answer, not an error
    result = await press_button(hass, flow_id)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_TOKEN] == ""
