# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Device triggers: "action" with the press as its subtype, for a device that reports presses (a remote, a button).

The triggers listen to the `zhac_action` event the event platform puts on the bus.
"""

from typing import Any

import voluptuous as vol
from homeassistant.components.device_automation import DEVICE_TRIGGER_BASE_SCHEMA
from homeassistant.components.homeassistant.triggers import event as event_trigger
from homeassistant.const import CONF_DEVICE_ID, CONF_DOMAIN, CONF_PLATFORM, CONF_TYPE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.trigger import TriggerActionType, TriggerInfo
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN, EVENT_ACTION
from .hub import ZhacDevice
from .mapping import device_triggers

CONF_SUBTYPE = "subtype"
TYPE_ACTION = "action"

TRIGGER_SCHEMA = DEVICE_TRIGGER_BASE_SCHEMA.extend(
    {vol.Required(CONF_TYPE): TYPE_ACTION, vol.Required(CONF_SUBTYPE): cv.string}
)


def _hub_device(hass: HomeAssistant, device_id: str) -> ZhacDevice | None:
    """The hub's device behind a device registry entry, while the hub of the entry that owns it is loaded."""
    if (device := dr.async_get(hass).async_get(device_id)) is None:
        return None
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        if entry.entry_id == device.config_entry_id:
            hub = entry.runtime_data
            return next((d for d in hub.devices.values() if (DOMAIN, hub.identity(d)) in device.identifiers), None)
    return None


async def async_get_triggers(hass: HomeAssistant, device_id: str) -> list[dict[str, Any]]:
    """One trigger per press value the device lists."""
    if (device := _hub_device(hass, device_id)) is None:
        return []
    return [
        {
            CONF_PLATFORM: "device",
            CONF_DOMAIN: DOMAIN,
            CONF_DEVICE_ID: device_id,
            CONF_TYPE: trigger_type,
            CONF_SUBTYPE: subtype,
        }
        for trigger_type, subtype in device_triggers(device.specs)
    ]


async def async_attach_trigger(
    hass: HomeAssistant, config: ConfigType, action: TriggerActionType, trigger_info: TriggerInfo
) -> CALLBACK_TYPE:
    return await event_trigger.async_attach_trigger(
        hass,
        event_trigger.TRIGGER_SCHEMA(
            {
                event_trigger.CONF_PLATFORM: "event",
                event_trigger.CONF_EVENT_TYPE: EVENT_ACTION,
                event_trigger.CONF_EVENT_DATA: {CONF_DEVICE_ID: config[CONF_DEVICE_ID], "action": config[CONF_SUBTYPE]},
            }
        ),
        action,
        trigger_info,
        platform_type="device",
    )
