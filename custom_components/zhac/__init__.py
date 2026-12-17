# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""ZHAC: Home Assistant integration for the ZHAC Zigbee hub (WebSocket API)."""

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import AuthFailed, HubClient, HubError, UnsupportedApi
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
    hub = ZhacHub(lambda: HubClient(session, host, port, token), entry.unique_id)
    issue_id = f"unsupported_api_{entry.entry_id}"  # one per hub
    try:
        await hub.async_start()
    except AuthFailed as err:
        raise ConfigEntryAuthFailed(f"the hub at {host} did not accept the token") from err
    except UnsupportedApi as err:  # not a link problem: a retry finds the same version
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="unsupported_api",
            translation_placeholders={"name": entry.title, "version": err.version},
        )
        raise ConfigEntryError(f"the hub at {host} uses API {err.version}: update the ZHAC integration") from err
    except HubError as err:
        raise ConfigEntryNotReady(f"cannot reach the hub at {host}: {err}") from err
    ir.async_delete_issue(hass, DOMAIN, issue_id)
    # No task may outlive the entry: not when it unloads (also after a setup that fails from here on), not at shutdown.
    entry.async_on_unload(hub.async_stop)

    async def _stop(_: Event) -> None:
        await hub.async_stop()

    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _stop))
    entry.runtime_data = hub

    @callback
    def _register_hub() -> None:
        """The hub's own device, after each snapshot (setup, and every reconnect): a firmware update shows."""
        if not hub.connected:
            return
        info = hub.info
        assert info is not None  # async_start read it
        dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, info.mac)},
            manufacturer="ZHAC",
            model=f"ZHAC hub ({info.target})" if info.target else "ZHAC hub",
            name=entry.title,
            sw_version=info.fw,
            configuration_url=f"http://{host}/" if port == DEFAULT_PORT else f"http://{host}:{port}/",
        )

    _register_hub()
    entry.async_on_unload(hub.add_availability_listener(_register_hub))

    @callback
    def _remove_stale_devices() -> None:
        """Remove this entry's devices that are neither the hub nor one it has now."""
        registry = dr.async_get(hass)
        on_the_hub = _identifiers_on_the_hub(hub)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            if device.identifiers.isdisjoint(on_the_hub):
                registry.async_remove_device(device.id)

    @callback
    def _device_changed(kind: str, _ieee_hex: str) -> None:
        if kind == "removed":
            _remove_stale_devices()

    _remove_stale_devices()  # also those removed while Home Assistant was away
    entry.async_on_unload(hub.add_device_listener(_device_changed))
    entry.async_on_unload(hub.add_auth_failed_listener(lambda: entry.async_start_reauth(hass)))
    # The reload runs setup, which fails with the issue: one place creates it.
    entry.async_on_unload(
        hub.add_unsupported_api_listener(lambda _version: hass.config_entries.async_schedule_reload(entry.entry_id))
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ZhacConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ZhacConfigEntry) -> None:
    """Deleting an entry that failed on a newer-major hub must not leave its repair card behind."""
    ir.async_delete_issue(hass, DOMAIN, f"unsupported_api_{entry.entry_id}")


async def async_remove_config_entry_device(hass: HomeAssistant, entry: ZhacConfigEntry, device: dr.DeviceEntry) -> bool:
    """The delete button of a device: for one the hub no longer has, never for the hub itself or one it has."""
    if entry.state is ConfigEntryState.LOADED:
        return device.identifiers.isdisjoint(_identifiers_on_the_hub(entry.runtime_data))
    # Nothing tells what an unloaded hub has: a device it still has comes back at the next setup.
    return (DOMAIN, entry.unique_id) not in device.identifiers


def _identifiers_on_the_hub(hub: ZhacHub) -> set[tuple[str, str]]:
    """The device registry identifiers of the hub itself and of every device it has now."""
    assert hub.info is not None  # async_start read it
    return {(DOMAIN, hub.info.mac), *((DOMAIN, hub.identity(device)) for device in hub.devices.values())}
