# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Diagnostics: the hub and its devices as the integration sees them, without secrets, PINs or identities.

A device's `support` and `support_gaps` are as of the last snapshot or `device.added`: a fresh `device.get` for every
device on every download is not cheap.
"""

import re
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import REDACTED, async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from . import ZhacConfigEntry
from .const import CONF_TOKEN

TO_REDACT = {CONF_TOKEN, CONF_HOST, "mac", "ip", "ieee", "ieee_hex"}

# An IEEE as the hub writes it ("0x00124B0001000001"), as hex only, or in colons, wherever it sits in a string
# (a device nobody named is called by its IEEE).
_IEEE = re.compile(r"(?<![0-9a-fA-F])(?:(?:0x)?[0-9a-fA-F]{16}|(?:[0-9a-fA-F]{2}[:-]){7}[0-9a-fA-F]{2})(?![0-9a-fA-F])")

# Keypad and lock PINs, which the hub pushes to its local clients with the press (zcl_attribute.h kZclSecretKeys).
_SECRET_KEYS = (
    "action_code",
    "pin_code",
    "unlock_door",
    "unlock_door_with_timeout",
    "ephemeral_pin_code",
    "admin_code",
    "last_added_user_code",
)


def _is_secret(key: Any) -> bool:
    """zcl_attr_key_is_secret: a secret key itself, or on one endpoint (`<key>_<label>`, any label but an empty one)."""
    return isinstance(key, str) and any(
        key == secret or (key.startswith(f"{secret}_") and len(key) > len(secret) + 1) for secret in _SECRET_KEYS
    )


def _scrub(value: Any) -> Any:
    """`value` as plain lists and dicts, with every secret's value and every IEEE in a string, at any depth, replaced."""
    if isinstance(value, str):
        return _IEEE.sub(REDACTED, value)
    if isinstance(value, Mapping):
        return {_scrub(key): REDACTED if _is_secret(key) else _scrub(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_scrub(item) for item in value]
    return value


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ZhacConfigEntry) -> dict[str, Any]:
    hub = entry.runtime_data
    diagnostics = {
        "config_entry": {"data": dict(entry.data)},
        "hub": {**(asdict(hub.info) if hub.info else {}), "connected": hub.connected},
        "devices": [
            {
                "name": device.name,
                "vendor": device.vendor,
                "model": device.model,
                "local": device.local,
                "offline": device.offline,
                "exposes": device.exposes,
                "attrs": device.attrs,
                "specs": [asdict(spec) for spec in device.specs],
                "support": device.support,
                "support_gaps": device.support_gaps,
            }
            for device in hub.devices.values()
        ],
    }
    return async_redact_data(_scrub(diagnostics), TO_REDACT)
