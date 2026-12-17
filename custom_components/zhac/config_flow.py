# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Config flow: by address (user), by discovery (zeroconf), and a new token (reauth).

The flow only signs in and asks the hub for its MAC (`net.status`): that is the entry's unique id, so a hub that
changes address is the same entry. It never reads the hub's devices; setup does.
"""

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .api import AuthFailed, HubClient, HubError
from .const import CONF_TOKEN, DEFAULT_PORT, DOMAIN

_TOKEN = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
        vol.Optional(CONF_TOKEN, default=""): _TOKEN,
    }
)
TOKEN_SCHEMA = vol.Schema({vol.Required(CONF_TOKEN): _TOKEN})


def _token(user_input: dict[str, Any]) -> str:
    """The token as typed, without the white space a paste brings along (each wrong try counts toward a lockout)."""
    return user_input.get(CONF_TOKEN, "").strip()


async def _async_probe(hass: HomeAssistant, host: str, port: int, token: str) -> tuple[str, str | None]:
    """Sign in to the hub and return its MAC and hostname. Raises AuthFailed (the token) or HubError (the rest)."""
    client = HubClient(async_get_clientsession(hass), host, port, token)
    try:
        await client.connect()
        net = await client.request("net.status")
        mac, hostname = net["mac"], net.get("hostname")
        if not isinstance(mac, str) or not mac:
            raise TypeError("no mac")
    except (KeyError, TypeError, AttributeError) as err:
        raise HubError(f"unexpected net.status reply: {err!r}") from err
    finally:
        await client.close()
    return mac, hostname if isinstance(hostname, str) and hostname else None


class ZhacConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._host = ""
        self._port = DEFAULT_PORT
        self._name = ""  # what a discovered hub is called in the list and on the confirm card
        self._needs_token = False  # a discovered hub with sign-in on

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host, port, token = user_input[CONF_HOST].strip(), user_input[CONF_PORT], _token(user_input)
            try:
                mac, hostname = await _async_probe(self.hass, host, port, token)
            except AuthFailed:
                errors["base"] = "invalid_auth"
            except HubError:
                errors["base"] = "cannot_connect"
            else:
                return await self._async_create(host, port, token, mac, hostname)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_zeroconf(self, discovery_info: ZeroconfServiceInfo) -> ConfigFlowResult:
        if "zhac" not in discovery_info.properties:
            return self.async_abort(reason="not_zhac_device")
        self._host = discovery_info.host
        self._port = discovery_info.port or DEFAULT_PORT
        self._name = self._host
        # A hub with sign-in on tells nothing without its token, so a hub already set up under this address is
        # recognised by the address; one with sign-in off by its MAC, which also follows it to a new address.
        self._async_abort_entries_match({CONF_HOST: self._host})
        try:
            mac, hostname = await _async_probe(self.hass, self._host, self._port, "")
        except AuthFailed:
            self._needs_token = True
        except HubError:
            return self.async_abort(reason="cannot_connect")
        else:
            await self.async_set_unique_id(format_mac(mac))
            self._abort_if_unique_id_configured(updates={CONF_HOST: self._host, CONF_PORT: self._port})
            self._name = hostname or self._host
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            token = _token(user_input)
            try:
                mac, hostname = await _async_probe(self.hass, self._host, self._port, token)
            except AuthFailed:
                errors["base"] = "invalid_auth"
                self._needs_token = True  # sign-in was turned on since the discovery: ask for the token
            except HubError:
                errors["base"] = "cannot_connect"
            else:
                return await self._async_create(self._host, self._port, token, mac, hostname)
        return self.async_show_form(
            step_id="zeroconf_confirm",
            data_schema=TOKEN_SCHEMA if self._needs_token else vol.Schema({}),
            description_placeholders={"name": self._name},
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token = _token(user_input)
            try:
                mac, _ = await _async_probe(self.hass, entry.data[CONF_HOST], entry.data[CONF_PORT], token)
            except AuthFailed:
                errors["base"] = "invalid_auth"
            except HubError:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(format_mac(mac))
                self._abort_if_unique_id_mismatch(reason="wrong_hub")  # the address may have gone to another hub
                return self.async_update_reload_and_abort(entry, data_updates={CONF_TOKEN: token})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=TOKEN_SCHEMA,
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def _async_create(self, host: str, port: int, token: str, mac: str, hostname: str | None) -> ConfigFlowResult:
        # A discovery card of the same hub must not abort a hub added by hand; it goes when this entry is made.
        await self.async_set_unique_id(format_mac(mac), raise_on_progress=False)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host, CONF_PORT: port})
        return self.async_create_entry(
            title=hostname or host, data={CONF_HOST: host, CONF_PORT: port, CONF_TOKEN: token}
        )
