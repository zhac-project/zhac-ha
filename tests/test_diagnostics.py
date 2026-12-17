# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Diagnostics: what a user may paste into an issue holds no token, address, MAC or IEEE."""

import json
from collections.abc import Awaitable, Callable

import pytest
from fake_hub import HUB_MAC, FakeHub, device_row
from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.zhac.const import CONF_TOKEN
from custom_components.zhac.diagnostics import async_get_config_entry_diagnostics

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")

IEEE_A = "0x00124B0001000001"
IEEE_B = "0x00124B0001000002"
TOKEN = "s3cret-token"


async def test_diagnostics_redacts_token_and_ieee(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: Callable[[MockConfigEntry], Awaitable[None]],
) -> None:
    fake_hub.token = TOKEN
    config_entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, CONF_TOKEN: TOKEN})
    fake_hub.devices[IEEE_A] = device_row(
        IEEE_A,
        name=f"Lamp {IEEE_A}",  # a device nobody named is called by its IEEE
        attrs={
            "state": True,
            "parent": "00124b0001000002",  # lower case, no 0x
            "neighbours": [IEEE_B, {"ieee": "00:12:4b:00:01:00:00:03", "lqi": 120}],
            "note": f"paired next to {IEEE_B}",
        },
    )
    fake_hub.devices[IEEE_B] = device_row(IEEE_B, name="Door", exposes=[], attrs={})
    await setup_entry(config_entry)

    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)

    text = json.dumps(diagnostics, default=str).lower()
    for secret in (TOKEN, fake_hub.host, HUB_MAC, "00124b000100000", "00:12:4b:00:01:00:00"):
        assert secret.lower() not in text
    # ... and everything else is still there
    assert diagnostics["config_entry"] == {"data": {"host": REDACTED, "port": fake_hub.port, "token": REDACTED}}
    assert diagnostics["hub"] == {
        "mac": REDACTED,
        "fw": "v2026121601",
        "sku": "wired",
        "target": "esp32s31",
        "hostname": "zhac-test",
        "host": REDACTED,
        "identify": False,
        "connected": True,
    }
    door, lamp = sorted(diagnostics["devices"], key=lambda device: device["name"])
    assert door["name"] == "Door"
    assert door["exposes"] == []
    assert lamp["name"] == f"Lamp {REDACTED}"
    assert lamp["vendor"] == "IKEA"
    assert lamp["attrs"]["state"] is True
    assert lamp["attrs"]["parent"] == REDACTED
    assert lamp["attrs"]["neighbours"] == [REDACTED, {"ieee": REDACTED, "lqi": 120}]
    assert lamp["attrs"]["note"] == f"paired next to {REDACTED}"
    assert lamp["exposes"] == [{"name": "state", "type": "binary", "access": 7}]
    assert lamp["specs"][0]["platform"] == "switch"
    assert lamp["specs"][0]["key"] == "state"
    assert lamp["offline"] is False
    assert lamp["local"] is False


async def test_diagnostics_redacts_keypad_and_lock_pins(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: Callable[[MockConfigEntry], Awaitable[None]],
) -> None:
    # The hub pushes these to its local clients with the press (zcl_attr_key_is_secret), so the device holds them.
    fake_hub.devices[IEEE_A] = device_row(
        IEEE_A,
        name="Keypad",
        attrs={
            "action": "arm_all_zones",
            "action_code": "1234",
            "pin_code_l1": "0000",
            "admin_code_2": "9999",
            "pin_code_": "x",  # no label after the "_": not a secret key
            "pin_codes": "x",
            "users": [{"unlock_door": "4321"}],  # at any depth
        },
    )
    await setup_entry(config_entry)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["devices"][0]["attrs"] == {
        "action": "arm_all_zones",
        "action_code": REDACTED,
        "pin_code_l1": REDACTED,
        "admin_code_2": REDACTED,
        "pin_code_": "x",
        "pin_codes": "x",
        "users": [{"unlock_door": REDACTED}],
    }


async def test_diagnostics_include_support(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: Callable[[MockConfigEntry], Awaitable[None]],
) -> None:
    gaps = [{"reason": "unmapped_cluster", "ep": 1, "cluster": 1794}]
    fake_hub.devices[IEEE_A] = device_row(IEEE_A) | {"support": "generic_partial", "support_gaps": gaps}
    await setup_entry(config_entry)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diagnostics["devices"][0]["support"] == "generic_partial"
    assert diagnostics["devices"][0]["support_gaps"] == gaps
