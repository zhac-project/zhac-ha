# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""ZHAC: Home Assistant integration for the ZHAC Zigbee hub (WebSocket API)."""

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import AuthFailed, HubClient, HubError
from .const import CONF_TOKEN, DEFAULT_PORT, DOMAIN, PLATFORMS
from .hub import ZhacHub

type ZhacConfigEntry = ConfigEntry[ZhacHub]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

SERVICE_PERMIT_JOIN = "permit_join"
ATTR_DURATION = "duration"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
PERMIT_JOIN_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_DURATION, default=254): vol.All(vol.Coerce(int), vol.Range(min=0, max=254)),
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    hass.services.async_register(DOMAIN, SERVICE_PERMIT_JOIN, _async_permit_join, schema=PERMIT_JOIN_SCHEMA)
    return True


async def _async_permit_join(call: ServiceCall) -> None:
    """Open the network of every loaded hub, or of the one `config_entry_id` names."""
    entries = call.hass.config_entries.async_loaded_entries(DOMAIN)
    if (entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID)) is not None:
        entries = [entry for entry in entries if entry.entry_id == entry_id]
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_hub")
    failed: list[str] = []
    for entry in entries:  # one hub that is away must not keep the others closed
        try:
            await entry.runtime_data.async_permit_join(call.data[ATTR_DURATION])
        except HubError as err:
            failed.append(f"{entry.title}: {err}")
    if failed:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="permit_join_failed",
            translation_placeholders={"errors": "; ".join(failed)},
        )


async def async_setup_entry(hass: HomeAssistant, entry: ZhacConfigEntry) -> bool:
    session = async_get_clientsession(hass)
    host, port, token = entry.data[CONF_HOST], entry.data[CONF_PORT], entry.data.get(CONF_TOKEN, "")
    hub = ZhacHub(lambda: HubClient(session, host, port, token))
    try:
        await hub.async_start()
    except AuthFailed as err:
        raise ConfigEntryAuthFailed(f"the hub at {host} did not accept the token") from err
    except HubError as err:
        raise ConfigEntryNotReady(f"cannot reach the hub at {host}: {err}") from err
    # No task may outlive the entry: not when it unloads (also after a setup that fails from here on), not at shutdown.
    entry.async_on_unload(hub.async_stop)

    async def _stop(_: Event) -> None:
        await hub.async_stop()

    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _stop))
    entry.runtime_data = hub

    info = hub.info
    assert info is not None  # async_start read it
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, info.mac)},
        manufacturer="ZHAC",
        model=info.sku or info.target,
        name=entry.title,
        sw_version=info.fw,
        configuration_url=f"http://{host}/" if port == DEFAULT_PORT else f"http://{host}:{port}/",
    )

    @callback
    def _device_changed(kind: str, ieee_hex: str) -> None:
        if kind == "removed":
            registry = dr.async_get(hass)
            if device := registry.async_get_device_by_identifier((DOMAIN, ieee_hex), entry.entry_id):
                registry.async_remove_device(device.id)

    entry.async_on_unload(hub.add_device_listener(_device_changed))
    entry.async_on_unload(hub.add_auth_failed_listener(lambda: entry.async_start_reauth(hass)))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ZhacConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
