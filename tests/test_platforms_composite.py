# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The composite platforms (light, climate, cover, lock, fan) on a fake hub.

Commands are the values.py functions' output, written through the hub; no entity ever shows a state the hub did not
report (a queued write changes nothing either).
"""

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from fake_hub import FakeHub, until
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceNotSupported, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry
from test_platforms_simple import HEX_A, IEEE_A, entity_id, get_state, start
from test_values import COVER, DIMMER_100, FAN_BINARY, FAN_WORDED, HEATER, LIGHT, LOCK_BINARY, LOCK_WORDED, TRV

from custom_components.zhac.mapping import build_entities
from custom_components.zhac.values import light_on_values

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")

SetupFn = Callable[[MockConfigEntry], Awaitable[None]]


def sent(*values: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The fake hub's `calls` for these device.attr.set writes, in order."""
    return [("device.attr.set", {"ieee": IEEE_A, "values": v}) for v in values]


async def push(fake_hub: FakeHub, **attrs: Any) -> None:
    for key, value in attrs.items():
        await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": key, "value": value})


async def pushed(fake_hub: FakeHub, config_entry: MockConfigEntry, **attrs: Any) -> None:
    """Push, and wait until the hub object has them: its listeners (the state writes) have run by then, so a state
    that does not change by the push can be checked at once, which `until` on the state cannot."""
    await push(fake_hub, **attrs)
    device = config_entry.runtime_data.devices[HEX_A]
    await until(lambda: all(device.attrs.get(key) == value for key, value in attrs.items()))


def a_spec(exposes: list[dict[str, Any]], platform: str):
    return next(s for s in build_entities(exposes) if s.platform == platform)


# --- light ---------------------------------------------------------------------------------------------------


async def test_light_turn_on_brightness_and_ct(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, LIGHT, {"state": False, "brightness": 10})
    light = entity_id(hass, "light", HEX_A, "light")
    assert light == "light.probe"  # the device's main entity is named like the device
    spec = a_spec(LIGHT, "light")

    await hass.services.async_call(
        "light", "turn_on", {"entity_id": light, "brightness": 128, "color_temp_kelvin": 2700}, blocking=True
    )
    assert fake_hub.calls == sent(light_on_values(spec, brightness=128, color_temp_kelvin=2700))
    assert fake_hub.calls[0][1]["values"] == {"brightness": 127, "color_temp": 370, "state": 1}
    assert get_state(hass, light).state == "off"  # the state is the hub's to report

    fake_hub.calls.clear()
    await hass.services.async_call("light", "turn_on", {"entity_id": light}, blocking=True)
    await hass.services.async_call("light", "turn_on", {"entity_id": light, "xy_color": [0.3127, 0.329]}, blocking=True)
    await hass.services.async_call("light", "turn_on", {"entity_id": light, "hs_color": [30.5, 40]}, blocking=True)
    assert fake_hub.calls == sent(
        {"state": 1},
        {"color_xy": "0.3127,0.329", "state": 1},  # a colour goes as the hub's "a,b" string, never a list
        {"color_hs": "30.5,40.0", "state": 1},
    )

    fake_hub.calls.clear()
    await hass.services.async_call("light", "turn_off", {"entity_id": light, "transition": 2}, blocking=True)
    assert fake_hub.calls == sent({"state": 0})  # no transition role: nothing to pass it to, and HA drops it
    await hass.services.async_call("light", "turn_on", {"entity_id": light, "brightness": 0}, blocking=True)
    assert fake_hub.calls[-1] == sent({"state": 0})[0]  # brightness 0 is turn_off


async def test_light_state_from_attrs(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    attrs = {
        "state": True,
        "brightness": 254,
        "color_temp": 370,
        "color_xy": "0.3127,0.3290",
        "color_hs": "30.5,40.0",
        "color_mode": "xy",
    }
    await start(fake_hub, config_entry, setup_entry, LIGHT, attrs)
    light = entity_id(hass, "light", HEX_A, "light")

    state = get_state(hass, light)
    assert state.state == "on"
    assert state.attributes["supported_color_modes"] == ["color_temp", "hs", "xy"]  # a valid set, sorted by HA
    assert (state.attributes["min_color_temp_kelvin"], state.attributes["max_color_temp_kelvin"]) == (2202, 4000)
    assert state.attributes["color_mode"] == "xy"
    assert state.attributes["brightness"] == 255
    assert state.attributes["xy_color"] == (0.3127, 0.329)
    assert state.attributes["color_temp_kelvin"] is None  # not the mode in use

    await push(fake_hub, color_mode="color_temp")
    await until(lambda: get_state(hass, light).attributes["color_mode"] == "color_temp")
    assert get_state(hass, light).attributes["color_temp_kelvin"] == 2702
    await push(fake_hub, brightness=127, state=False)
    await until(lambda: get_state(hass, light).state == "off")
    assert get_state(hass, light).attributes["color_mode"] is None  # off: HA shows none
    await push(fake_hub, state=True)
    await until(lambda: get_state(hass, light).attributes.get("brightness") == 128)


async def test_light_brightness_only_is_a_valid_mode_set(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, DIMMER_100, {"state": True, "brightness": 50}, "Dimmer")
    light = entity_id(hass, "light", HEX_A, "light")
    state = get_state(hass, light)
    assert state.state == "on"
    assert state.attributes["supported_color_modes"] == ["brightness"]
    assert state.attributes["color_mode"] == "brightness"
    assert state.attributes["brightness"] == 128
    assert "min_color_temp_kelvin" not in state.attributes

    # What a plain dimmer cannot take is dropped by Home Assistant before it gets here.
    await hass.services.async_call(
        "light", "turn_on", {"entity_id": light, "brightness": 255, "color_temp_kelvin": 3000}, blocking=True
    )
    await hass.services.async_call("light", "turn_on", {"entity_id": light, "hs_color": [1, 2]}, blocking=True)
    assert fake_hub.calls == sent({"brightness": 100, "state": 1}, {"state": 1})


async def test_light_turn_on_queued_keeps_state(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, LIGHT, {"state": False, "brightness": 10})
    fake_hub.queued_ieee.add(IEEE_A)  # the hub queues the write: done later, confirmed by the device
    light = entity_id(hass, "light", HEX_A, "light")

    await hass.services.async_call("light", "turn_on", {"entity_id": light, "brightness": 255}, blocking=True)
    await hass.async_block_till_done()
    assert fake_hub.calls == sent({"brightness": 254, "state": 1})
    state = get_state(hass, light)
    assert state.state == "off" and state.attributes["brightness"] is None  # neither on nor brighter until reported


async def test_light_hub_refusal_is_a_home_assistant_error(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, LIGHT, {"state": False})
    fake_hub.error_cmds["device.attr.set"] = "device busy"
    with pytest.raises(HomeAssistantError, match="device busy"):
        await hass.services.async_call(
            "light", "turn_on", {"entity_id": entity_id(hass, "light", HEX_A, "light")}, blocking=True
        )


# --- climate -------------------------------------------------------------------------------------------------


async def test_climate_set_temperature_and_mode(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    attrs = {
        "local_temperature": 21.5,
        "current_heating_setpoint": 22,
        "system_mode": "heat",
        "preset": "manual",
        "running_state": "heat",
        "fan_mode": "auto",
    }
    await start(fake_hub, config_entry, setup_entry, TRV, attrs, "Valve")
    climate = entity_id(hass, "climate", HEX_A, "climate")
    assert climate == "climate.valve"

    state = get_state(hass, climate)
    assert state.state == "heat"
    a = state.attributes
    assert (a["current_temperature"], a["temperature"], a["hvac_action"]) == (21.5, 22, "heating")
    assert (a["preset_mode"], a["fan_mode"]) == ("manual", "auto")
    assert a["hvac_modes"] == ["auto", "off", "heat"]  # the words Home Assistant has, in its order
    assert (a["min_temp"], a["max_temp"]) == (5, 35)
    assert (a["preset_modes"], a["fan_modes"]) == (["manual", "schedule"], ["low", "high", "auto"])
    assert a["supported_features"] == 1 | 8 | 16 | 128 | 256  # temperature, fan, preset, turn off and on

    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": climate, "temperature": 23.5}, blocking=True
    )
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": climate, "temperature": 19, "hvac_mode": "auto"}, blocking=True
    )
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": climate, "hvac_mode": "off"}, blocking=True
    )
    await hass.services.async_call(
        "climate", "set_preset_mode", {"entity_id": climate, "preset_mode": "schedule"}, blocking=True
    )
    await hass.services.async_call("climate", "set_fan_mode", {"entity_id": climate, "fan_mode": "low"}, blocking=True)
    await hass.services.async_call("climate", "turn_off", {"entity_id": climate}, blocking=True)
    await hass.services.async_call("climate", "turn_on", {"entity_id": climate}, blocking=True)
    assert fake_hub.calls == sent(
        {"current_heating_setpoint": 23.5},
        {"current_heating_setpoint": 19, "system_mode": "auto"},  # one write, whole numbers as ints
        {"system_mode": "off"},
        {"preset": "schedule"},
        {"fan_mode": "low"},
        {"system_mode": "off"},
        {"system_mode": "heat"},
    )
    assert get_state(hass, climate).state == "heat"  # still what the hub reported

    await push(fake_hub, system_mode="off", running_state="idle", current_heating_setpoint=17.5)
    await until(lambda: get_state(hass, climate).state == "off")
    assert get_state(hass, climate).attributes["hvac_action"] == "idle"
    assert get_state(hass, climate).attributes["temperature"] == 17.5


async def test_climate_refuses_what_the_device_does_not_list(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, TRV, {"system_mode": "heat", "preset": "none"}, "Valve")
    climate = entity_id(hass, "climate", HEX_A, "climate")
    assert get_state(hass, climate).attributes["preset_mode"] is None  # the device's "none" is no preset

    def call(service: str, **data: Any) -> Awaitable[Any]:
        return hass.services.async_call("climate", service, {"entity_id": climate, **data}, blocking=True)

    with pytest.raises(ServiceValidationError):
        await call("set_preset_mode", preset_mode="none")  # not offered: the mapping drops the device's "none"
    with pytest.raises(ServiceValidationError):
        await call("set_preset_mode", preset_mode="eco")
    with pytest.raises(ServiceValidationError):
        await call("set_fan_mode", fan_mode="turbo")
    with pytest.raises(ServiceValidationError):
        await call("set_hvac_mode", hvac_mode="cool")
    with pytest.raises(ServiceValidationError):
        await call("set_temperature", temperature=40)  # over the setpoint's 35
    # Home Assistant does not check the mode that rides on set_temperature: the values function does.
    with pytest.raises(ServiceValidationError, match="cool"):
        await call("set_temperature", temperature=20, hvac_mode="cool")
    assert fake_hub.calls == []  # none of them reached the hub


async def test_climate_heater_without_mode_switch(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    attrs = {"local_temperature": 68.5, "occupied_heating_setpoint": 70, "running_state": True}
    await start(fake_hub, config_entry, setup_entry, HEATER, attrs, "Heater")
    climate = entity_id(hass, "climate", HEX_A, "climate")
    state = get_state(hass, climate)
    assert state.state == "heat"  # its only mode
    assert state.attributes["hvac_modes"] == ["heat"]
    assert state.attributes["hvac_action"] == "heating"
    assert state.attributes["supported_features"] == 1  # no power switch, no presets, no fan

    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": climate, "hvac_mode": "heat"}, blocking=True
    )
    assert fake_hub.calls == []  # always heating: nothing to send, no empty write either
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": climate, "temperature": 20}, blocking=True
    )
    assert fake_hub.calls == sent({"occupied_heating_setpoint": 68})  # 20 C in the heater's own °F
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call("climate", "turn_off", {"entity_id": climate}, blocking=True)


# --- cover ---------------------------------------------------------------------------------------------------


async def test_cover_open_close_stop_position(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, COVER, {"state": "CLOSE", "position": 0, "tilt": 0}, "Blind")
    cover = entity_id(hass, "cover", HEX_A, "cover")
    assert cover == "cover.blind"
    state = get_state(hass, cover)
    assert state.state == "closed"
    assert state.attributes["current_position"] == 0
    assert state.attributes["supported_features"] == 1 | 2 | 4 | 8 | 128  # open close position stop tilt position

    for service, data in (
        ("open_cover", {}),
        ("close_cover", {}),
        ("stop_cover", {}),
        ("set_cover_position", {"position": 40}),
        ("set_cover_tilt_position", {"tilt_position": 50}),
    ):
        await hass.services.async_call("cover", service, {"entity_id": cover, **data}, blocking=True)
    assert fake_hub.calls == sent(
        {"state": "OPEN"},
        {"state": "CLOSE"},
        {"state": "STOP"},
        {"position": 40},
        {"tilt": 45},  # tilt 0..90
    )
    assert get_state(hass, cover).state == "closed"  # nothing is assumed

    await push(fake_hub, state="OPEN", position=60, tilt=45)
    await until(lambda: get_state(hass, cover).state == "open")
    assert get_state(hass, cover).attributes["current_position"] == 60
    assert get_state(hass, cover).attributes["current_tilt_position"] == 50
    await push(fake_hub, position=0)  # the word still says open: it decides
    await push(fake_hub, state="STOP")  # a stop with a position: closed only at 0
    await until(lambda: get_state(hass, cover).state == "closed")
    await push(fake_hub, position=30)
    await until(lambda: get_state(hass, cover).state == "open")


async def test_cover_only_offers_what_the_device_can_do(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    position_only = [{"name": "position", "type": "numeric", "access": 3, "value_min": 0, "value_max": 254}]
    await start(fake_hub, config_entry, setup_entry, position_only, {"position": 127}, "Slider")
    cover = entity_id(hass, "cover", HEX_A, "cover")
    state = get_state(hass, cover)
    assert state.attributes["supported_features"] == 4  # set position, nothing else
    assert state.attributes["current_position"] == 50  # 127 of 0..254
    assert state.state == "open"

    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call("cover", "open_cover", {"entity_id": cover}, blocking=True)
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call("cover", "stop_cover", {"entity_id": cover}, blocking=True)
    await hass.services.async_call("cover", "set_cover_position", {"entity_id": cover, "position": 35}, blocking=True)
    assert fake_hub.calls == sent({"position": 89})  # round(0.35 * 254) in the device's range
    await push(fake_hub, position=89)  # what the hub reports once it has the 35 % written above
    await until(lambda: get_state(hass, cover).attributes["current_position"] == 35)  # reads back as set
    await push(fake_hub, position=253)
    await until(lambda: get_state(hass, cover).attributes["current_position"] == 100)  # to the nearest percent


async def test_cover_without_stop_word_has_no_stop(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    exposes = [{"name": "state", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE"]}]
    await start(fake_hub, config_entry, setup_entry, exposes, {"state": "CLOSE"}, "Shutter")
    cover = entity_id(hass, "cover", HEX_A, "cover")
    assert get_state(hass, cover).attributes["supported_features"] == 1 | 2
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call("cover", "stop_cover", {"entity_id": cover}, blocking=True)
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call(
            "cover", "set_cover_position", {"entity_id": cover, "position": 5}, blocking=True
        )
    assert fake_hub.calls == []


async def test_cover_stop_without_position_keeps_what_was_shown(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    exposes = [{"name": "state", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]}]
    await start(fake_hub, config_entry, setup_entry, exposes, {"state": "STOP"}, "Shutter")
    cover = entity_id(hass, "cover", HEX_A, "cover")
    assert get_state(hass, cover).state == "unknown"  # a stop says nothing of where it is, and nothing came before

    for word, shown in (
        ("CLOSE", "closed"),
        ("STOP", "closed"),  # as HA's MQTT cover: the stop leaves it as it was
        ("OPEN", "open"),
        ("STOP", "open"),
        ("CLOSE", "closed"),
    ):
        await pushed(fake_hub, config_entry, state=word)
        assert get_state(hass, cover).state == shown, word
    assert "current_position" not in get_state(hass, cover).attributes


# --- lock ----------------------------------------------------------------------------------------------------


async def test_lock_lock_unlock(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, LOCK_BINARY, {"lock_state": 1}, "Door")
    lock = entity_id(hass, "lock", HEX_A, "lock")
    assert lock == "lock.door"
    assert get_state(hass, lock).state == "locked"

    await hass.services.async_call("lock", "unlock", {"entity_id": lock}, blocking=True)
    await hass.services.async_call("lock", "lock", {"entity_id": lock}, blocking=True)
    assert fake_hub.calls == sent({"lock_state": 0}, {"lock_state": 1})
    assert get_state(hass, lock).state == "locked"

    await push(fake_hub, lock_state=0)
    await until(lambda: get_state(hass, lock).state == "unlocked")
    await push(fake_hub, lock_state="jammed")
    await until(lambda: get_state(hass, lock).state == "unknown")

    fake_hub.error_cmds["device.attr.set"] = "device busy"
    with pytest.raises(HomeAssistantError, match="device busy"):
        await hass.services.async_call("lock", "lock", {"entity_id": lock}, blocking=True)


async def test_lock_worded_shape_writes_the_command_key(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    # zigbee2mqtt's shape: LOCK / UNLOCK go to `state`, what the lock is reports on `lock_state`.
    await start(fake_hub, config_entry, setup_entry, LOCK_WORDED, {"lock_state": "unlocked"}, "Door")
    lock = entity_id(hass, "lock", HEX_A, "lock")
    assert get_state(hass, lock).state == "unlocked"

    await hass.services.async_call("lock", "lock", {"entity_id": lock}, blocking=True)
    await hass.services.async_call("lock", "unlock", {"entity_id": lock}, blocking=True)
    assert fake_hub.calls == sent({"state": "LOCK"}, {"state": "UNLOCK"})

    await push(fake_hub, lock_state="locked")
    await until(lambda: get_state(hass, lock).state == "locked")
    await push(fake_hub, lock_state="not_fully_locked")
    await until(lambda: get_state(hass, lock).state == "unknown")


# --- fan -----------------------------------------------------------------------------------------------------


async def test_fan_on_off_preset(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, FAN_BINARY, {"fan_state": False, "fan_mode": "low"}, "Hood")
    fan = entity_id(hass, "fan", HEX_A, "fan")
    assert fan == "fan.hood"
    state = get_state(hass, fan)
    assert state.state == "off"
    assert state.attributes["preset_modes"] == ["low", "medium", "high", "auto"]
    assert state.attributes["preset_mode"] == "low"
    assert state.attributes["supported_features"] == 8 | 16 | 32  # preset, turn off, turn on

    await hass.services.async_call("fan", "turn_on", {"entity_id": fan}, blocking=True)
    await hass.services.async_call("fan", "turn_on", {"entity_id": fan, "preset_mode": "high"}, blocking=True)
    await hass.services.async_call("fan", "set_preset_mode", {"entity_id": fan, "preset_mode": "medium"}, blocking=True)
    await hass.services.async_call("fan", "turn_off", {"entity_id": fan}, blocking=True)
    assert fake_hub.calls == sent(
        {"fan_state": 1}, {"fan_state": 1, "fan_mode": "high"}, {"fan_mode": "medium"}, {"fan_state": 0}
    )
    assert get_state(hass, fan).state == "off"

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "fan", "set_preset_mode", {"entity_id": fan, "preset_mode": "turbo"}, blocking=True
        )
    assert len(fake_hub.calls) == 4

    await push(fake_hub, fan_state=True, fan_mode="high")
    await until(lambda: get_state(hass, fan).state == "on")
    assert get_state(hass, fan).attributes["preset_mode"] == "high"


async def test_fan_where_the_mode_word_is_the_power(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, FAN_WORDED, {"fan_mode": "off"}, "Hood")
    fan = entity_id(hass, "fan", HEX_A, "fan")
    assert get_state(hass, fan).state == "off"
    assert get_state(hass, fan).attributes["preset_modes"] == ["low", "medium", "high"]

    await hass.services.async_call("fan", "turn_on", {"entity_id": fan}, blocking=True)
    await hass.services.async_call("fan", "turn_on", {"entity_id": fan, "preset_mode": "low"}, blocking=True)
    await hass.services.async_call("fan", "turn_off", {"entity_id": fan}, blocking=True)
    assert fake_hub.calls == sent({"fan_mode": "on"}, {"fan_mode": "low"}, {"fan_mode": "off"})

    await push(fake_hub, fan_mode="medium")
    await until(lambda: get_state(hass, fan).state == "on")
    assert get_state(hass, fan).attributes["preset_mode"] == "medium"


async def test_fan_with_no_word_to_switch_on_has_no_turn_on(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    only_off = [{"name": "fan_mode", "type": "enum", "access": 3, "values": ["off"]}]
    await start(fake_hub, config_entry, setup_entry, only_off, {"fan_mode": "off"}, "Hood")
    fan = entity_id(hass, "fan", HEX_A, "fan")
    assert get_state(hass, fan).attributes["supported_features"] == 16  # turn off only
    with pytest.raises(ServiceNotSupported):
        await hass.services.async_call("fan", "turn_on", {"entity_id": fan}, blocking=True)
    assert fake_hub.calls == []
