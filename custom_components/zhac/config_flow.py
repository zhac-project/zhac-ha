# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Config flow: by address (user), by discovery (zeroconf), and a new token (reauth).

The flow only signs in and asks the hub for its MAC (`net.status`): that is the entry's unique id, so a hub that
changes address is the same entry. It never reads the hub's devices; setup does.

A hub with sign-in on needs its token. Where none was typed (the user step, the discovery card, the reauth card) the
flow asks the hub's public status whether sign-in is on, which costs no refused sign-in (each counts toward the hub's
lockout of this address), and then offers a menu: type the token, or press the hub's button (api.async_pair), after
which the hub hands the token over and the flow signs in with it as if it had been typed. The button is offered only
when the hub says it has one.
"""

import asyncio
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import SOURCE_REAUTH, ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from .api import (
    AuthFailed,
    HubClient,
    HubError,
    PairExpired,
    PairRefused,
    PairUnavailable,
    async_hub_status,
    async_pair,
)
from .const import CONF_TOKEN, DEFAULT_PORT, DOMAIN

PAIR_POLL_S = 1.0  # between two looks at the hub's answer
PAIR_TIMEOUT_S = 70.0  # the hub waits for the button a minute

_TOKEN = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
        vol.Optional(CONF_TOKEN, default=""): _TOKEN,
    }
)
TOKEN_SCHEMA = vol.Schema({vol.Required(CONF_TOKEN): _TOKEN})
# Where the token may be left empty: that asks for the hub's button instead.
OPTIONAL_TOKEN_SCHEMA = vol.Schema({vol.Optional(CONF_TOKEN, default=""): _TOKEN})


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
        self._pair_button = False  # the hub's public status says it has a button to press
        self._pair_task: asyncio.Task[str] | None = None  # async_pair, while the hub waits for its button

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host, port, token = user_input[CONF_HOST].strip(), user_input[CONF_PORT], _token(user_input)
            self._host, self._port, self._name = host, port, host
            try:
                if not token and await self._async_sign_in_is_on():  # none typed: the button or the token
                    return await self.async_step_auth_method()
                mac, hostname = await _async_probe(self.hass, host, port, token)
            except AuthFailed:
                if not token:  # turned on since the status was read
                    return await self.async_step_auth_method()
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
            if await self._async_sign_in_is_on():
                self._needs_token = True
            else:
                mac, hostname = await _async_probe(self.hass, self._host, self._port, "")
                await self.async_set_unique_id(format_mac(mac))
                self._abort_if_unique_id_configured(updates={CONF_HOST: self._host, CONF_PORT: self._port})
                self._name = hostname or self._host
        except AuthFailed:
            self._needs_token = True
        except HubError:
            return self.async_abort(reason="cannot_connect")
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_zeroconf_confirm()

    async def async_step_zeroconf_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            token = _token(user_input)
            try:
                if not token and await self._async_sign_in_is_on():
                    self._needs_token = True  # on at the discovery, or turned on since
                    return await self.async_step_auth_method()
                mac, hostname = await _async_probe(self.hass, self._host, self._port, token)
            except AuthFailed:
                self._needs_token = True  # sign-in was turned on since the discovery: ask for the token
                if not token:
                    return await self.async_step_auth_method()
                errors["base"] = "invalid_auth"
            except HubError:
                errors["base"] = "cannot_connect"
            else:
                return await self._async_create(self._host, self._port, token, mac, hostname)
        return self.async_show_form(
            step_id="zeroconf_confirm",
            data_schema=OPTIONAL_TOKEN_SCHEMA if self._needs_token else vol.Schema({}),
            description_placeholders={"name": self._name},
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        self._host, self._port, self._name = entry.data[CONF_HOST], entry.data[CONF_PORT], entry.title
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token = _token(user_input)
            try:
                if not token and await self._async_sign_in_is_on():
                    return await self.async_step_auth_method()
                mac, hostname = await _async_probe(self.hass, self._host, self._port, token)
            except AuthFailed:
                if not token:
                    return await self.async_step_auth_method()
                errors["base"] = "invalid_auth"
            except HubError:
                errors["base"] = "cannot_connect"
            else:
                return await self._async_complete(token, mac, hostname)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=OPTIONAL_TOKEN_SCHEMA,
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def _async_sign_in_is_on(self) -> bool:
        """Whether the hub's public status says sign-in is on (no sign-in is tried, so none is counted as refused).

        Also learns whether the hub has a button to press. Raises HubError.
        """
        status = await async_hub_status(async_get_clientsession(self.hass), self._host, self._port)
        self._pair_button = status.get("pair_button") is True
        return status.get("auth_enabled") is True

    async def async_step_auth_method(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The hub has sign-in on and no token was typed: press the hub's button, or enter the token."""
        if not self._pair_button:  # no button on this hub, or a firmware from before it: the token it is
            return self._show_token_form()
        return self.async_show_menu(
            step_id="auth_method", menu_options=["pair", "token"], description_placeholders={"name": self._name}
        )

    def _show_token_form(self, errors: dict[str, str] | None = None) -> ConfigFlowResult:
        return self.async_show_form(
            step_id="token", data_schema=TOKEN_SCHEMA, description_placeholders={"name": self._name}, errors=errors
        )

    async def async_step_token(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The token typed in, for a hub reached by any of the paths above."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = _token(user_input)
            try:
                mac, hostname = await _async_probe(self.hass, self._host, self._port, token)
            except AuthFailed:
                errors["base"] = "invalid_auth"
            except HubError:
                errors["base"] = "cannot_connect"
            else:
                return await self._async_complete(token, mac, hostname)
        return self._show_token_form(errors)

    async def async_step_pair(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Wait for the owner to hold the hub's button. HA calls this again when the task is done, or the dialog closes."""
        if self._pair_task is None:
            session = async_get_clientsession(self.hass)
            self._pair_task = self.hass.async_create_task(
                async_pair(session, self._host, self._port, PAIR_POLL_S, PAIR_TIMEOUT_S), "zhac pair"
            )
        if not self._pair_task.done():
            return self.async_show_progress(
                step_id="pair", progress_action="press_button", progress_task=self._pair_task
            )
        return self.async_show_progress_done(next_step_id="pair_done")

    async def async_step_pair_done(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The token the hub handed over, signed in as if it had been typed."""
        task, self._pair_task = self._pair_task, None
        assert task is not None
        try:
            token = task.result()
        except PairUnavailable:
            return self._show_token_form({"base": "no_button"})  # this hub has none: the token it is
        except PairExpired:
            return self.async_abort(reason="pair_expired")
        except PairRefused as err:  # busy: another device is waiting for the button, so the owner must not press it
            return self._show_token_form({"base": err.reason})
        except HubError:
            return self._show_token_form({"base": "cannot_connect"})
        try:
            mac, hostname = await _async_probe(self.hass, self._host, self._port, token)
        except AuthFailed:
            return self._show_token_form({"base": "invalid_auth"})
        except HubError:
            return self._show_token_form({"base": "cannot_connect"})
        return await self._async_complete(token, mac, hostname)

    async def _async_complete(self, token: str, mac: str, hostname: str | None) -> ConfigFlowResult:
        """Signed in with `token`: a new token for the entry being re-authenticated, else a new entry."""
        if self.source == SOURCE_REAUTH:
            await self.async_set_unique_id(format_mac(mac))
            self._abort_if_unique_id_mismatch(reason="wrong_hub")  # the address may have gone to another hub
            return self.async_update_reload_and_abort(self._get_reauth_entry(), data_updates={CONF_TOKEN: token})
        return await self._async_create(self._host, self._port, token, mac, hostname)

    async def _async_create(self, host: str, port: int, token: str, mac: str, hostname: str | None) -> ConfigFlowResult:
        # A discovery card of the same hub must not abort a hub added by hand; it goes when this entry is made.
        await self.async_set_unique_id(format_mac(mac), raise_on_progress=False)
        self._abort_if_unique_id_configured(updates={CONF_HOST: host, CONF_PORT: port})
        return self.async_create_entry(
            title=hostname or host, data={CONF_HOST: host, CONF_PORT: port, CONF_TOKEN: token}
        )
