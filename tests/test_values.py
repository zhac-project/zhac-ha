# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""State and command values: what the hub receives and what Home Assistant shows, as the MQTT path has them.

The MQTT path is ha_discovery.cpp's config (payload_on/off "1"/"0", brightness_scale, the mired range, the xy/hs
topics, the climate action template, the cover/lock/fan words) plus command_value_json (a payload becomes a number,
a bool or a string) and state_payload (a bool is "1"/"0"); ws_bridge_attr_set then takes the JSON value.

Mirrored C++ cases:
  test_ha_discovery.cpp test_topics_and_payloads   command_value_json  -> test_command_text_*
                                                   state_payload       -> test_native_value_*
  test_command_rx.cpp                              a 47-character key, a 90-byte and a 1023-byte text, a 630-byte
                                                   object text, taken whole -> test_text_values_pass_whole
  test_publish_value.cpp                           "temperature 21.5" and a "single" press reach HA as they are
                                                   -> test_native_value_*
Skipped, none of them a value conversion:
  test_command_rx.cpp      the topic parse and queueing, a device-topic "ON" -> {"state":"ON"} (an MQTT-only z2m
                           convenience), the 1024-byte refusal (the hub's own limit, it answers the error), the
                           secret-key log lines
  test_publish_value.cpp   the notificationComplete "" follow-up, the retained flags, the secret clean-up (MQTT
                           retain mechanics; there is no broker here)
  test_ha_discovery.cpp    x100_to_json (the hub's shadow to JSON; the value arrives as JSON already)
"""

import pytest
from homeassistant.util.percentage import percentage_to_ranged_value, ranged_value_to_percentage

from custom_components.zhac.mapping import EntitySpec, build_entities
from custom_components.zhac.values import (
    ClimateState,
    CoverState,
    LightState,
    climate_state,
    climate_values,
    cover_state,
    cover_values,
    fan_state,
    fan_values,
    is_on,
    light_off_values,
    light_on_values,
    light_state,
    lock_state,
    lock_values,
    native_value,
    set_values,
)


def spec(exposes, key=None) -> EntitySpec:
    specs = build_entities(exposes)
    if key is None:
        assert len(specs) == 1, [s.key for s in specs]
        return specs[0]
    return next(s for s in specs if s.key == key)


LIGHT = [
    {"name": "state", "type": "binary", "access": 3},
    {"name": "brightness", "type": "numeric", "access": 3, "value_min": 0, "value_max": 254},
    {"name": "color_temp", "type": "numeric", "access": 3, "unit": "mired", "value_min": 250, "value_max": 454},
    {"name": "color_xy", "type": "numeric", "access": 3},
    {"name": "color_hs", "type": "numeric", "access": 3},
]
DIMMER_100 = [
    {"name": "state", "type": "binary", "access": 3},
    {"name": "brightness", "type": "numeric", "access": 3, "value_min": 0, "value_max": 100},
]
TRV = [
    {"name": "local_temperature", "type": "numeric", "access": 1, "unit": "°C"},
    {"name": "current_heating_setpoint", "type": "numeric", "access": 3, "unit": "°C",
     "value_min": 5, "value_max": 35},
    {"name": "system_mode", "type": "enum", "access": 3, "values": ["off", "heat", "auto", "emergency_heating"]},
    {"name": "preset", "type": "enum", "access": 3, "values": ["none", "manual", "schedule"]},
    {"name": "running_state", "type": "enum", "access": 1, "values": ["idle", "heat"]},
    {"name": "fan_mode", "type": "enum", "access": 3, "values": ["low", "high", "auto"]},
]
HEATER = [  # no mode switch, a binary running_state
    {"name": "local_temperature", "type": "numeric", "access": 1},
    {"name": "occupied_heating_setpoint", "type": "numeric", "access": 3, "unit": "°F"},
    {"name": "running_state", "type": "binary", "access": 1},
]
COVER = [
    {"name": "state", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]},
    {"name": "position", "type": "numeric", "access": 3, "unit": "%", "value_min": 0, "value_max": 100},
    {"name": "tilt", "type": "numeric", "access": 3, "value_min": 0, "value_max": 90},
]
LOCK_BINARY = [{"name": "lock_state", "type": "binary", "access": 3}]
LOCK_WORDED = [
    {"name": "state", "type": "enum", "access": 2, "values": ["LOCK", "UNLOCK"]},
    {"name": "lock_state", "type": "enum", "access": 1, "values": ["not_fully_locked", "locked", "unlocked"]},
]
FAN_BINARY = [
    {"name": "fan_state", "type": "binary", "access": 3},
    {"name": "fan_mode", "type": "enum", "access": 3, "values": ["low", "medium", "high", "auto"]},
]
FAN_WORDED = [{"name": "fan_mode", "type": "enum", "access": 3, "values": ["off", "low", "medium", "high", "on"]}]


# --- is_on ---------------------------------------------------------------------------------------------------


def test_is_on_tolerates_bool_int_and_words():
    s = EntitySpec("switch", "state", None, {"state": "state"}, value_on="ON")
    assert [is_on(s, v) for v in (True, 1, "ON", "on", 1.0)] == [True] * 5
    assert [is_on(s, v) for v in ("OFF", "off", False, 0, "false")] == [False] * 5
    assert is_on(s, None) is None
    assert is_on(s, "maybe") is None and is_on(s, 2) is None and is_on(s, {"a": 1}) is None


def test_is_on_without_value_on_uses_the_convention():
    s = spec([{"name": "child_lock", "type": "binary", "access": 3}])
    assert s.value_on is None and s.value_off is None
    assert is_on(s, True) is True and is_on(s, "true") is True and is_on(s, "1") is True
    assert is_on(s, False) is False and is_on(s, "false") is False and is_on(s, "0") is False
    assert is_on(s, "LOCK") is None


def test_is_on_value_on_and_off_win_over_the_convention():
    swapped = EntitySpec("switch", "k", None, {"state": "k"}, value_on=0, value_off=1)
    assert is_on(swapped, 0) is True and is_on(swapped, 1) is False
    words = EntitySpec("binary_sensor", "k", None, {"value": "k"}, value_on="open", value_off="closed")
    assert is_on(words, "OPEN") is True and is_on(words, "closed") is False and is_on(words, "ajar") is None


def test_is_on_applies_inverted_once_after_the_comparison():
    contact = spec([{"name": "contact", "type": "binary", "access": 1}])
    assert contact.inverted
    assert is_on(contact, True) is False  # z2m contact=true is closed, HA's door "on" is open
    assert is_on(contact, False) is True
    assert is_on(contact, None) is None and is_on(contact, "?") is None  # unknown stays unknown
    worded = EntitySpec("binary_sensor", "k", None, {"value": "k"}, value_on="ON", inverted=True)
    assert is_on(worded, "ON") is False and is_on(worded, "OFF") is True


# --- native_value (state_payload, the publish rules) ---------------------------------------------------------


def test_native_value_numbers_pass_as_numbers():
    temp = spec([{"name": "temperature", "type": "numeric", "access": 1, "unit": "°C"}])
    assert native_value(temp, 21.5) == 21.5 and native_value(temp, 21) == 21  # test_publish_value: "21.5" as is
    assert native_value(temp, "21.37") == 21.37 and native_value(temp, 21.0) == 21
    assert native_value(temp, True) == 1  # state_payload: true is "1"
    assert native_value(temp, "unknown") is None and native_value(temp, "") is None
    number = spec([{"name": "offset", "type": "numeric", "access": 3, "value_min": -2.5, "value_max": 2.5}])
    assert native_value(number, -0.5) == -0.5 and native_value(number, "3") == 3


def test_native_value_text_like_platforms_get_text():
    mode = spec([{"name": "operating_mode", "type": "enum", "access": 1, "values": ["a", "b"]}])
    assert mode.platform == "sensor" and mode.state_class is None
    assert native_value(mode, "restore") == "restore"  # state_payload("\"restore\"") == restore
    assert native_value(mode, True) == "1" and native_value(mode, False) == "0"
    assert native_value(mode, 3) == "3" and native_value(mode, 21.37) == "21.37"
    select = spec([{"name": "power_on_behavior", "type": "enum", "access": 3, "values": ["on", "off"]}])
    assert native_value(select, "off") == "off"
    event = spec([{"name": "action", "type": "enum", "access": 1, "values": ["single", "double"]}])
    assert event.platform == "event" and native_value(event, "single") == "single"  # a press as it is


def test_native_value_nothing_to_publish_is_none():
    mode = spec([{"name": "operating_mode", "type": "enum", "access": 1, "values": ["a"]}])
    temp = spec([{"name": "temperature", "type": "numeric", "access": 1, "unit": "°C"}])
    for s in (mode, temp):
        assert native_value(s, None) is None  # state_payload("null") fails
        assert native_value(s, {"a": 1}) is None and native_value(s, [1]) is None  # an object or array is not published


# --- set_values (command_value_json: a payload becomes a number, a bool or a string) -------------------------


@pytest.fixture
def text_spec():
    return spec([{"name": "note", "type": "text", "access": 3}])


def test_command_text_becomes_number_bool_or_string(text_spec):
    def sent(text):
        return set_values(text_spec, "value", text)["note"]

    assert sent("1") == 1 and sent("-3") == -3 and sent(" 254 ") == 254
    assert sent("21.0") == 21 and isinstance(sent("21.0"), int)  # an all-zero fraction is dropped
    assert sent("21.50") == 21.5
    assert sent("true") is True and sent("false") is False
    for word in ("heat", 'say "hi"', "1.2.3", "-", "", "ON", "True"):
        assert sent(word) == word, word
    assert sent("a\tb\nc") == "abc"  # control characters are dropped, as the payload parse does


def test_text_values_pass_whole():
    long_key = "allow_the_use_of_an_external_temperature_sensor"  # 47 characters, the longest key
    text = spec([{"name": long_key, "type": "text", "access": 3}])
    assert len(long_key) == 47
    for value in ("x" * 90, "h" * 1023, '{"input_configurations":[' + "0" * 600 + "]}"):  # the last: a 630-byte object
        assert set_values(text, "value", value) == {long_key: value}


def test_set_values_switch_writes_one_and_zero():
    sw = spec([{"name": "state", "type": "binary", "access": 3}])
    assert sw.platform == "switch"
    assert set_values(sw, "state", True) == {"state": 1}
    assert set_values(sw, "state", False) == {"state": 0}
    on = set_values(sw, "state", True)["state"]
    assert type(on) is int  # payload_on "1" is the number 1, not true


def test_set_values_number_and_select():
    num = spec([{"name": "offset", "type": "numeric", "access": 3, "value_min": -2.5, "value_max": 2.5}])
    assert set_values(num, "value", 21.0) == {"offset": 21} and type(set_values(num, "value", 21.0)["offset"]) is int
    assert set_values(num, "value", -0.5) == {"offset": -0.5}
    assert set_values(num, "value", 3) == {"offset": 3}
    sel = spec([{"name": "mode", "type": "enum", "access": 3, "values": ["heat", "1"]}])
    assert set_values(sel, "value", "heat") == {"mode": "heat"}
    assert set_values(sel, "value", "1") == {"mode": 1}  # as the MQTT payload "1" reaches the hub


def test_unknown_role_raises_valueerror(text_spec):
    sw = spec([{"name": "state", "type": "binary", "access": 3}])
    with pytest.raises(ValueError):
        set_values(sw, "value", True)  # a switch has "state"
    with pytest.raises(ValueError):
        set_values(text_spec, "state", "x")
    with pytest.raises(ValueError):
        set_values(text_spec, "nope", "x")
    with pytest.raises(ValueError):
        set_values(spec(TRV), "target", 21)  # a climate has its own function
    sensor = spec([{"name": "temperature", "type": "numeric", "access": 1, "unit": "°C"}])
    with pytest.raises(ValueError):
        set_values(sensor, "value", 1)  # not writable
    with pytest.raises(ValueError):
        set_values(sw, "state", "ON")  # a switch takes a bool
    with pytest.raises(ValueError):
        set_values(spec([{"name": "offset", "type": "numeric", "access": 3}]), "value", "abc")
    # the composite functions refuse a role the spec does not have
    plain = spec(DIMMER_100)
    with pytest.raises(ValueError):
        light_on_values(plain, color_temp_kelvin=2700)
    with pytest.raises(ValueError):
        light_on_values(plain, xy=(0.3, 0.3))
    with pytest.raises(ValueError):
        light_on_values(plain, hs=(10.0, 20.0))
    with pytest.raises(ValueError):
        climate_values(spec(HEATER), preset="eco")
    with pytest.raises(ValueError):
        climate_values(spec(HEATER), fan_mode="low")
    with pytest.raises(ValueError):
        cover_values(spec([{"name": "position", "type": "numeric", "access": 3}]), tilt=10)
    with pytest.raises(ValueError):
        fan_values(spec([{"name": "fan_mode", "type": "binary", "access": 3}]), preset="low")


# --- light ---------------------------------------------------------------------------------------------------


def test_light_on_values_scales_brightness():
    s = spec(LIGHT)
    assert s.extra["brightness_max"] == 254
    assert light_on_values(s, brightness=255) == {"brightness": 254, "state": 1}
    assert light_on_values(s, brightness=1)["brightness"] == 1
    assert light_on_values(s, brightness=128)["brightness"] == 127  # round(128 * 254 / 255)
    assert light_on_values(s, brightness=0)["brightness"] == 1  # never rounds down to off: that is turn_off
    small = spec(DIMMER_100)
    assert small.extra["brightness_max"] == 100
    assert light_on_values(small, brightness=255)["brightness"] == 100
    assert light_on_values(small, brightness=1)["brightness"] == 1  # round(0.39) is 0, lifted to 1
    assert light_on_values(small, brightness=128)["brightness"] == 50


def test_light_on_values_plain_turn_on_and_off():
    s = spec(LIGHT)
    assert light_on_values(s) == {"state": 1}
    assert light_off_values(s) == {"state": 0}
    assert type(light_on_values(s)["state"]) is int
    gang = spec(
        [
            {"name": "state_l1", "type": "binary", "access": 3},
            {"name": "brightness_l1", "type": "numeric", "access": 3, "value_min": 0, "value_max": 254},
        ]
    )
    assert light_on_values(gang, brightness=255) == {"brightness_l1": 254, "state_l1": 1}
    assert light_off_values(gang) == {"state_l1": 0}


def test_light_on_values_style_goes_before_the_switch_on():
    # HA's on_command_type "last": the style topics, then payload_on; the hub reorders the message anyway
    assert list(light_on_values(spec(LIGHT), brightness=100, color_temp_kelvin=3000)) == [
        "brightness",
        "color_temp",
        "state",
    ]


def test_light_color_temp_kelvin_to_mired():
    s = spec(LIGHT)
    assert light_on_values(s, color_temp_kelvin=2700)["color_temp"] == 370
    assert light_on_values(s, color_temp_kelvin=6500)["color_temp"] == 153  # floor(153.8), as HA's util: not 154
    assert type(light_on_values(s, color_temp_kelvin=2700)["color_temp"]) is int
    with pytest.raises(ValueError):
        light_on_values(s, color_temp_kelvin=0)
    assert light_state(s, {"color_temp": 370}).color_temp_kelvin == 2702  # floor(2702.7)
    assert light_state(s, {"color_temp": 153}).color_temp_kelvin == 6535  # floor(6535.9), not 6536
    assert light_state(s, {"color_temp": 250}).color_temp_kelvin == 4000
    assert light_state(s, {"color_temp": 0}).color_temp_kelvin is None


def test_light_xy_value_shape():
    # kTzColor takes `color_xy` only as a string "x,y" (_shared.cpp: parse_pair, ValueType::StringRef); a JSON string
    # is a string value in ws_bridge_attr_set (device_cmd_json.cpp), a list would be its JSON text and be refused.
    s = spec(LIGHT)
    assert light_on_values(s, xy=(0.3127, 0.329)) == {"color_xy": "0.3127,0.329", "state": 1}
    assert light_on_values(s, xy=(0.5, 0.25))["color_xy"] == "0.5,0.25"
    assert isinstance(light_on_values(s, xy=(0.3127, 0.329))["color_xy"], str)
    # color_hs: "h,s" (0-360, 0-100), the same string shape
    assert light_on_values(s, hs=(30.5, 40.0)) == {"color_hs": "30.5,40.0", "state": 1}


def test_light_state_reads_the_hubs_values():
    s = spec(LIGHT)
    assert s.extra["color_modes"] == ("color_temp", "xy", "hs")
    attrs = {
        "state": True,
        "brightness": 254,
        "color_temp": 370,
        "color_xy": "0.3127,0.3290",
        "color_hs": "30.5,40.0",
        "color_mode": "xy",
    }
    assert light_state(s, attrs) == LightState(True, 255, "xy", 2702, (0.3127, 0.329), (30.5, 40.0))
    assert light_state(s, {**attrs, "state": False, "brightness": 0}).on is False
    assert light_state(s, {**attrs, "state": False, "brightness": 0}).brightness == 0
    assert light_state(s, {**attrs, "color_mode": "hs"}).color_mode == "hs"
    assert light_state(s, {**attrs, "color_mode": "weird"}).color_mode == "color_temp"  # the first mode it has
    assert light_state(s, {}) == LightState(None, None, "color_temp", None, None, None)
    assert light_state(s, {"color_xy": "oops", "color_hs": "1,2,3"}).xy is None
    assert light_state(s, {"color_xy": "oops", "color_hs": "1,2,3"}).hs is None


def test_light_state_brightness_goes_back_to_ha_scale():
    s = spec(LIGHT)
    for hub, ha in ((1, 1), (127, 128), (254, 255)):
        assert light_state(s, {"brightness": hub}).brightness == ha
    small = spec(DIMMER_100)
    assert light_state(small, {"state": 1, "brightness": 50}) == LightState(True, 128, "brightness", None, None, None)
    assert light_state(small, {"brightness": 100}).brightness == 255


def test_light_state_value_on_off_apply():
    s = EntitySpec("light", "light", None, {"state": "state", "brightness": "brightness"}, value_on="ON")
    assert light_state(s, {"state": "ON"}).on is True
    assert light_state(s, {"state": "OFF"}).on is False


# --- climate -------------------------------------------------------------------------------------------------


def test_climate_values_setpoint_and_mode():
    s = spec(TRV)
    assert climate_values(s, target=21.5) == {"current_heating_setpoint": 21.5}
    assert climate_values(s, target=21.0) == {"current_heating_setpoint": 21}
    assert type(climate_values(s, target=21.0)["current_heating_setpoint"]) is int
    assert climate_values(s, hvac_mode="off") == {"system_mode": "off"}
    assert climate_values(s, preset="manual") == {"preset": "manual"}
    assert climate_values(s, fan_mode="auto") == {"fan_mode": "auto"}
    assert climate_values(s, target=19, hvac_mode="heat", preset="schedule", fan_mode="low") == {
        "current_heating_setpoint": 19,
        "system_mode": "heat",
        "preset": "schedule",
        "fan_mode": "low",
    }
    assert climate_values(s) == {}
    with pytest.raises(ValueError):
        climate_values(s, hvac_mode="emergency_heating")  # not a Home Assistant mode, so not one of its modes


def test_climate_values_refuse_a_preset_or_fan_mode_the_spec_does_not_list():
    s = spec(TRV)
    assert s.extra["presets"] == ("manual", "schedule") and s.extra["fan_modes"] == ("low", "high", "auto")
    for preset in ("eco", "none", "Manual", ""):  # "none" is Home Assistant's, the mapping drops the device's
        with pytest.raises(ValueError, match="preset"):
            climate_values(s, preset=preset)
    for fan_mode in ("turbo", "AUTO", ""):
        with pytest.raises(ValueError, match="fan mode"):
            climate_values(s, fan_mode=fan_mode)
    # a spec that does list "none" (hand-built: the mapping never does) sends it as the device's own word
    keys = {"target": "t", "preset": "preset"}
    listed = EntitySpec("climate", "climate", None, keys, extra={"presets": ("none", "eco")})
    assert climate_values(listed, preset="none") == {"preset": "none"}


def test_climate_heater_without_mode_switch():
    s = spec(HEATER)
    assert s.unit == "°F" and s.extra["hvac_modes"] == ("heat",)
    assert climate_values(s, hvac_mode="heat") == {}  # always heating: nothing to send, as HA's MQTT climate
    assert climate_values(s, target=70) == {"occupied_heating_setpoint": 70}
    with pytest.raises(ValueError):
        climate_values(s, hvac_mode="cool")
    state = climate_state(s, {"local_temperature": 68.5, "occupied_heating_setpoint": 70, "running_state": True})
    assert state == ClimateState(68.5, 70.0, "heat", "heating", None, None)
    assert climate_state(s, {"running_state": False}).hvac_action == "idle"


def test_climate_state_reads_the_hubs_values():
    s = spec(TRV)
    attrs = {
        "local_temperature": 21.5,
        "current_heating_setpoint": 22,
        "system_mode": "heat",
        "preset": "manual",
        "running_state": "heat",
        "fan_mode": "auto",
    }
    assert climate_state(s, attrs) == ClimateState(21.5, 22.0, "heat", "heating", "manual", "auto")
    assert isinstance(climate_state(s, attrs).target, float)
    assert climate_state(s, {}) == ClimateState(None, None, None, None, None, None)
    unknown = {**attrs, "system_mode": "emergency_heating", "preset": "none", "fan_mode": "turbo"}
    assert climate_state(s, unknown) == ClimateState(21.5, 22.0, None, "heating", None, None)


@pytest.mark.parametrize(
    ("word", "action"),
    [
        ("heat", "heating"),
        ("cool", "cooling"),
        ("fan", "fan"),
        ("dry", "drying"),
        ("idle", "idle"),
        ("off", "off"),
        ("heating", "heating"),
        (True, "heating"),  # a binary running_state: "1"
        (1, "heating"),
        (False, "idle"),  # "0"
        (0, "idle"),
        ("emergency", None),  # not a Home Assistant action: HA's MQTT climate drops it
        (None, None),
    ],
)
def test_climate_action_follows_the_discovery_template(word, action):
    # {'heat':'heating','cool':'cooling','fan':'fan','dry':'drying','1':'heating','0':'idle'}, m.get(value, value)
    assert climate_state(spec(TRV), {"running_state": word}).hvac_action == action


# --- cover ---------------------------------------------------------------------------------------------------


def test_cover_values_commands_use_enum_words():
    s = spec(COVER)
    assert cover_values(s, command="open") == {"state": "OPEN"}
    assert cover_values(s, command="close") == {"state": "CLOSE"}
    assert cover_values(s, command="stop") == {"state": "STOP"}
    with pytest.raises(ValueError):
        cover_values(s, command="toggle")
    no_stop = spec([{"name": "state", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE"]}])
    assert cover_values(no_stop, command="close") == {"state": "CLOSE"}
    with pytest.raises(ValueError):
        cover_values(no_stop, command="stop")  # payload_stop is null: no stop
    position_only = spec([{"name": "position", "type": "numeric", "access": 3, "unit": "%"}])
    with pytest.raises(ValueError):
        cover_values(position_only, command="open")  # no command topic: HA's MQTT cover offers only the position
    assert cover_values(position_only, position=30) == {"position": 30}


def test_cover_values_position_and_tilt_in_the_devices_range():
    s = spec(COVER)
    assert cover_values(s, position=40) == {"position": 40}
    assert cover_values(s, position=100, tilt=50) == {"position": 100, "tilt": 45}  # tilt 0..90
    assert cover_values(s, command="open", position=100) == {"state": "OPEN", "position": 100}
    assert cover_values(s, position=250) == {"position": 100}  # clamped to the range
    wide = spec([{"name": "position", "type": "numeric", "access": 3, "value_min": 0, "value_max": 254}])
    assert wide.extra["position_open"] == 254
    assert cover_values(wide, position=50) == {"position": 127}
    assert type(cover_values(wide, position=50)["position"]) is int


def test_cover_state_from_position_and_words():
    s = spec(COVER)
    assert cover_state(s, {"state": "OPEN", "position": 100, "tilt": 45}) == CoverState(100, 50, False, False, False)
    assert cover_state(s, {"state": "CLOSE", "position": 0}) == CoverState(0, None, True, False, False)
    assert cover_state(s, {"position": 40}).is_closed is False
    assert cover_state(s, {"state": "CLOSE"}).is_closed is True  # no position yet: the word
    assert cover_state(s, {"state": "OPEN"}).is_closed is False
    assert cover_state(s, {"state": "opening", "position": 10}) == CoverState(10, None, False, True, False)
    assert cover_state(s, {"state": "closing"}).is_closing is True
    assert cover_state(s, {"state": "STOP"}).is_closed is None
    assert cover_state(s, {}) == CoverState(None, None, None, None, None)
    wide = spec([{"name": "position", "type": "numeric", "access": 3, "value_min": 0, "value_max": 254}])
    assert cover_state(wide, {"position": 127}).position == 50


def test_cover_state_word_decides_before_the_position():
    # HA's MQTT cover with both a state and a position topic: the state words decide, the position only without one
    # (and for "stopped", where the cover is closed at position 0 and open anywhere else).
    s = spec(COVER)
    assert cover_state(s, {"state": "OPEN", "position": 0}).is_closed is False  # opening: the word says so at once
    assert cover_state(s, {"state": "CLOSE", "position": 40}).is_closed is True  # closing
    assert cover_state(s, {"state": "STOP", "position": 0}).is_closed is True
    assert cover_state(s, {"state": "STOP", "position": 40}).is_closed is False
    assert cover_state(s, {"state": "weird", "position": 0}).is_closed is True  # a word that says nothing: the position
    assert cover_state(s, {"state": "weird", "position": 40}).is_closed is False
    assert cover_state(s, {"state": "weird"}).is_closed is None


def test_cover_state_stop_keeps_what_was_shown():
    s = spec([{"name": "state", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]}])
    assert cover_state(s, {"state": "STOP"}).is_closed is None  # nothing known before
    assert cover_state(s, {"state": "STOP"}, was_closed=True).is_closed is True  # as HA's MQTT cover: not moved on
    assert cover_state(s, {"state": "STOP"}, was_closed=False).is_closed is False
    assert cover_state(s, {"state": "OPEN"}, was_closed=True).is_closed is False  # a word that says something wins
    assert cover_state(s, {}, was_closed=True).is_closed is None  # only a stop keeps it


def _position_spec(lo, hi) -> EntitySpec:
    return EntitySpec(
        "cover", "cover", None, {"position": "position", "tilt": "tilt"},
        extra={"position_closed": lo, "position_open": hi, "tilt_min": lo, "tilt_max": hi},
    )  # fmt: skip


@pytest.mark.parametrize(("lo", "hi"), [(0, 254), (5, 250), (255, 0)])
def test_cover_position_round_trip_is_exact(lo, hi):
    # A position the user sets reads back as the same percentage (a range of 101 or more states has room for each).
    s = _position_spec(lo, hi)
    for percent in range(101):
        raw = cover_values(s, position=percent)["position"]
        assert cover_state(s, {"position": raw}).position == percent, (percent, raw)
        assert cover_state(s, {"tilt": raw}).tilt == percent, (percent, raw)


def test_cover_position_round_trip_in_a_narrow_range():
    # 0..90 has 91 states for 101 percentages, so some share a value; none is off by more than 1, and every value the
    # device can report survives being read and written back.
    s = _position_spec(0, 90)
    for percent in range(101):
        raw = cover_values(s, position=percent)["position"]
        assert abs(cover_state(s, {"position": raw}).position - percent) <= 1, (percent, raw)
    for raw in range(91):
        percent = cover_state(s, {"position": raw}).position
        assert cover_values(s, position=percent) == {"position": raw}, raw


@pytest.mark.parametrize(("lo", "hi"), [(0, 100), (0, 254), (1, 254), (0, 90), (100, 0), (255, 0), (10, 90), (5, 250)])
def test_cover_ranges_convert_close_to_ha_mqtt_covers(lo, hi):
    # HA's MQTT cover reads (position_closed + 1, position_open) as 1-100 with ranged_value_to_percentage (it rounds
    # down) and writes with round(percentage_to_ranged_value(...)). A write is the same here, whatever the ends; a
    # read rounds to the nearest instead (so a set position reads back as set): the same or 1 % above HA's.
    spec_ = _position_spec(lo, hi)
    for percent in range(101):
        want = round(percentage_to_ranged_value((lo + 1, hi), percent))
        assert cover_values(spec_, position=percent) == {"position": want}, percent
        assert cover_values(spec_, tilt=percent)["tilt"] == want, percent
    for raw in range(min(lo, hi) - 2, max(lo, hi) + 3):
        floor = min(100, max(0, ranged_value_to_percentage((lo + 1, hi), float(raw))))
        state = cover_state(spec_, {"position": raw, "tilt": raw})
        assert state.position == state.tilt, raw
        assert state.position - floor in (0, 1), raw


# --- lock ----------------------------------------------------------------------------------------------------


def test_lock_values_both_shapes():
    binary = spec(LOCK_BINARY)
    assert lock_values(binary, True) == {"lock_state": 1}
    assert lock_values(binary, False) == {"lock_state": 0}
    assert type(lock_values(binary, True)["lock_state"]) is int
    worded = spec(LOCK_WORDED)
    assert worded.keys == {"state": "lock_state", "command": "state"}
    assert lock_values(worded, True) == {"state": "LOCK"}  # the command key, not the one it reports on
    assert lock_values(worded, False) == {"state": "UNLOCK"}


def test_lock_values_hand_built_specs_need_no_words():
    bare = EntitySpec("lock", "lock", None, {"state": "lock_state"})  # no extra at all: the binary shape's 1 / 0
    assert lock_values(bare, True) == {"lock_state": 1}
    assert lock_values(bare, False) == {"lock_state": 0}
    blank = EntitySpec("lock", "lock", None, {"state": "lock_state", "command": ""})
    assert lock_values(blank, True) == {"lock_state": 1}  # an empty command key is none
    only_command = EntitySpec("lock", "lock", None, {"command": "state"}, extra={"lock": "LOCK", "unlock": "UNLOCK"})
    assert lock_values(only_command, False) == {"state": "UNLOCK"}  # no state role needed to write
    with pytest.raises(ValueError, match="state"):
        lock_values(EntitySpec("lock", "lock", None, {}), True)  # nowhere to write: a ValueError, not a KeyError


def test_lock_state_both_shapes():
    binary = spec(LOCK_BINARY)
    assert lock_state(binary, {"lock_state": 1}) is True and lock_state(binary, {"lock_state": True}) is True
    assert lock_state(binary, {"lock_state": 0}) is False and lock_state(binary, {"lock_state": False}) is False
    assert lock_state(binary, {"lock_state": "jammed"}) is None and lock_state(binary, {}) is None
    worded = spec(LOCK_WORDED)
    assert lock_state(worded, {"lock_state": "locked"}) is True
    assert lock_state(worded, {"lock_state": "unlocked"}) is False
    assert lock_state(worded, {"lock_state": "not_fully_locked"}) is None
    assert lock_state(worded, {"state": "LOCK"}) is None  # only the reported word counts


# --- fan -----------------------------------------------------------------------------------------------------


def test_fan_values_both_shapes():
    binary = spec(FAN_BINARY)
    assert fan_values(binary, on=True) == {"fan_state": 1}
    assert fan_values(binary, on=False) == {"fan_state": 0}
    assert fan_values(binary, preset="high") == {"fan_mode": "high"}
    assert fan_values(binary, on=True, preset="low") == {"fan_state": 1, "fan_mode": "low"}
    worded = spec(FAN_WORDED)
    assert fan_values(worded, on=True) == {"fan_mode": "on"}
    assert fan_values(worded, on=False) == {"fan_mode": "off"}
    assert fan_values(worded, preset="medium") == {"fan_mode": "medium"}
    assert fan_values(worded, on=True, preset="low") == {"fan_mode": "low"}  # the speed word is the power switch too
    assert fan_values(worded) == {}
    auto = spec([{"name": "fan_mode", "type": "enum", "access": 3, "values": ["off", "low", "auto"]}])
    assert fan_values(auto, on=True) == {"fan_mode": "auto"}
    only_off = spec([{"name": "fan_mode", "type": "enum", "access": 3, "values": ["off"]}])
    with pytest.raises(ValueError):
        fan_values(only_off, on=True)  # no word to switch on with


def test_fan_state_both_shapes():
    binary = spec(FAN_BINARY)
    assert fan_state(binary, {"fan_state": True, "fan_mode": "low"}) == (True, "low")
    assert fan_state(binary, {"fan_state": 0, "fan_mode": "high"}) == (False, "high")
    assert fan_state(binary, {"fan_state": "?"}) == (None, None)
    assert fan_state(binary, {}) == (None, None)
    worded = spec(FAN_WORDED)
    assert fan_state(worded, {"fan_mode": "high"}) == (True, "high")
    assert fan_state(worded, {"fan_mode": "off"}) == (False, None)
    assert fan_state(worded, {"fan_mode": "on"}) == (True, None)  # on, no speed
    assert fan_state(worded, {}) == (None, None)
