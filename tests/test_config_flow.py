# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The config flow: user, zeroconf and reauth, against the fake hub."""

from ipaddress import ip_address
from typing import Any

import pytest
from fake_hub import FakeHub
from homeassistant.config_entries import SOURCE_USER, SOURCE_ZEROCONF, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.zhac.const import CONF_TOKEN, DOMAIN

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")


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
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}
    assert CONF_TOKEN in result["data_schema"].schema  # not a dead end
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
