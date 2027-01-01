# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Exposes -> entity specs: the mapping the hub's MQTT discovery makes, pinned the same way.

Mirrors zhac-components/components/ha_bridge/test/host/test_ha_discovery.cpp (the exposes JSON is copied from it).
Skipped C++ cases, all MQTT or hub plumbing with no entity decision in them:
  test_parse_allocator             the JSON parse's allocator
  test_config_past_cap             the 1536-byte payload cap
  test_bridge_metrics              the hub's own diagnostic sensors (the half of test_bad_input_and_bridge that
                                   builds the bridge entity is skipped too; its bad-input half is mirrored)
  test_topics_and_payloads         topics, command and state payload conversions (values.py, a later task)
  test_retain                      retained-or-not publishing, secret keys
  test_timer_entities_single_gang  the hub's timer entities need the gang list, which is not an expose
  test_timer_entities_suffix       (same)
  test_no_gangs_no_entities        (same)
  test_support_url                 the discovery payload's origin block
test_timer_entities_beyond_cap is mirrored for its cap half only (test_only_first_128_exposes_read).
"""

import pytest

from custom_components.zhac.mapping import (
    MAX_EXPOSES,
    EntitySpec,
    build_entities,
    device_triggers,
)

PLATFORMS = {
    "sensor",
    "binary_sensor",
    "switch",
    "number",
    "select",
    "text",
    "event",
    "light",
    "climate",
    "cover",
    "lock",
    "fan",
}


def by_key(exposes) -> dict[str, EntitySpec]:
    specs = build_entities(exposes)
    assert len({s.key for s in specs}) == len(specs), "keys must be unique per device"
    assert {s.platform for s in specs} <= PLATFORMS
    return {s.key: s for s in specs}


# --- sensors and binary sensors (test_sensors_and_binary) -------------------------------------------------


def test_occupancy_binary_sensor():
    specs = by_key([{"name": "occupancy", "type": "binary", "access": 1}])
    occ = specs["occupancy"]
    assert occ.platform == "binary_sensor"
    assert occ.device_class == "occupancy"
    assert occ.name == "Occupancy"
    assert occ.keys == {"value": "occupancy"}
    assert occ.inverted is False
    assert occ.entity_category is None


def test_contact_is_inverted_door():
    con = by_key([{"name": "contact", "type": "binary", "access": 1}])["contact"]
    assert con.platform == "binary_sensor"
    assert con.device_class == "door"
    assert con.inverted is True


def test_temperature_sensor_class_needs_matching_unit():
    specs = by_key(
        [
            {"name": "temperature", "type": "numeric", "access": 1, "unit": "°C"},
            {"name": "illuminance", "type": "numeric", "access": 1, "unit": "lux"},
            {"name": "battery", "type": "numeric", "access": 1, "unit": "%", "category": "diagnostic"},
        ]
    )
    t = specs["temperature"]
    assert (t.platform, t.device_class, t.state_class, t.unit) == ("sensor", "temperature", "measurement", "°C")
    assert t.keys == {"value": "temperature"}
    # A unit HA does not accept for the class: keep the unit, drop the class.
    lux = specs["illuminance"]
    assert lux.device_class is None and lux.unit == "lux" and lux.state_class == "measurement"
    b = specs["battery"]
    assert b.device_class == "battery" and b.entity_category == "diagnostic"


def test_energy_total_increasing():
    e = by_key([{"name": "energy", "type": "numeric", "access": 1, "unit": "kWh"}])["energy"]
    assert (e.device_class, e.state_class, e.unit) == ("energy", "total_increasing", "kWh")


def test_channel_binary_classes():
    # A channel of a binary key takes the base key's class; a different property starting with the base takes none.
    exposes = [
        {"name": "water_leak_alarm_1", "type": "binary", "access": 1},
        {"name": "water_leak_alarm_2", "type": "binary", "access": 1},
        {"name": "contact_l1", "type": "binary", "access": 1},
        {"name": "occupancy_left", "type": "binary", "access": 1},
        {"name": "battery_low_1", "type": "binary", "access": 1},
        {"name": "water_leak_alarm_control", "type": "binary", "access": 1},
        {"name": "vibration_detection", "type": "binary", "access": 1},
        {"name": "smoke_alarm_silenced", "type": "binary", "access": 1},
    ]
    specs = by_key(exposes)
    assert len(specs) == 8
    assert specs["water_leak_alarm_1"].device_class == "moisture"
    assert specs["water_leak_alarm_2"].device_class == "moisture"
    assert specs["water_leak_alarm_2"].inverted is False
    assert specs["contact_l1"].device_class == "door" and specs["contact_l1"].inverted is True
    assert specs["occupancy_left"].device_class == "occupancy"
    assert specs["battery_low_1"].device_class == "battery"
    for k in ("water_leak_alarm_control", "vibration_detection", "smoke_alarm_silenced"):
        assert specs[k].device_class is None and specs[k].inverted is False


def test_channel_sensor_classes():
    specs = by_key(
        [
            {"name": "temperature_l1", "type": "numeric", "access": 1, "unit": "°C"},
            {"name": "power_2", "type": "numeric", "access": 1, "unit": "W"},
            {"name": "energy_left", "type": "numeric", "access": 1, "unit": "kWh"},
            {"name": "humidity_1", "type": "numeric", "access": 1, "unit": "lux"},
            {"name": "temperature_max", "type": "numeric", "access": 1, "unit": "°C"},
        ]
    )
    assert len(specs) == 5
    assert (specs["temperature_l1"].device_class, specs["temperature_l1"].state_class) == ("temperature", "measurement")
    assert specs["power_2"].device_class == "power"
    assert (specs["energy_left"].device_class, specs["energy_left"].state_class) == ("energy", "total_increasing")
    assert specs["humidity_1"].device_class is None
    assert specs["temperature_max"].device_class is None


# --- writable: switch, select, number, text (test_plug_select_number_and_skips) ---------------------------


def test_writable_binary_is_switch():
    specs = by_key(
        [
            {"name": "state", "type": "binary", "access": 3},
            {"name": "child_lock", "type": "binary", "access": 3, "category": "config"},
        ]
    )
    sw = specs["state"]
    assert sw.platform == "switch"
    assert sw.name is None  # the device's own entity
    assert sw.keys == {"state": "state"}
    cl = specs["child_lock"]
    assert cl.platform == "switch" and cl.name == "Child lock" and cl.entity_category == "config"


def test_writable_enum_is_select():
    sel = by_key(
        [
            {
                "name": "power_outage_memory",
                "type": "enum",
                "access": 3,
                "category": "config",
                "values": ["on", "off", "restore"],
            }
        ]
    )["power_outage_memory"]
    assert sel.platform == "select"
    assert sel.options == ("on", "off", "restore")
    assert sel.entity_category == "config"
    assert sel.name == "Power outage memory"
    assert sel.keys == {"value": "power_outage_memory"}


def test_writable_numeric_is_number():
    specs = by_key(
        [
            {
                "name": "current_heating_setpoint",
                "type": "numeric",
                "access": 3,
                "unit": "°C",
                "value_min": 5,
                "value_max": 35,
                "value_step": 1,
            },
            {"name": "calibration", "type": "numeric", "access": 3},
        ]
    )
    sp = specs["current_heating_setpoint"]
    assert sp.platform == "number"
    assert (sp.native_min, sp.native_max, sp.native_step, sp.unit) == (5, 35, 1, "°C")
    assert sp.keys == {"value": "current_heating_setpoint"}
    # Range unknown: do not let HA's default 1..100 reject values.
    cal = specs["calibration"]
    assert cal.platform == "number"
    assert (cal.native_min, cal.native_max, cal.native_step) == (-1000000, 1000000, None)
    assert cal.extra == {"mode": "box"}


def test_fractional_bounds():
    # The hub writes fractional bounds and steps (value_decimals): a number -2.5..2.5 step 0.1, a setpoint 5..45 / 0.5.
    specs = by_key(
        [
            {"name": "local_temperature", "type": "numeric", "access": 1, "unit": "°C"},
            {
                "name": "current_heating_setpoint",
                "type": "numeric",
                "access": 3,
                "unit": "°C",
                "value_min": 5,
                "value_max": 45,
                "value_step": 0.5,
            },
            {
                "name": "floor_sensor_calibration",
                "type": "numeric",
                "access": 3,
                "unit": "°C",
                "value_min": -2.5,
                "value_max": 2.5,
                "value_step": 0.1,
            },
        ]
    )
    c = specs["climate"]
    assert (c.extra["min_temp"], c.extra["max_temp"], c.extra["temp_step"]) == (5, 45, 0.5)
    n = specs["floor_sensor_calibration"]
    assert (n.native_min, n.native_max, n.native_step) == (-2.5, 2.5, 0.1)


def test_text_writable_is_text_else_sensor():
    specs = by_key(
        [
            {"name": "options", "type": "text", "access": 3},
            {"name": "note", "type": "text", "access": 1},
        ]
    )
    assert specs["options"].platform == "text"
    assert specs["note"].platform == "sensor"
    assert specs["note"].state_class is None


def test_plug_skips_write_only_and_nameless():
    exposes = [
        {"name": "state", "type": "binary", "access": 3},
        {"name": "power", "type": "numeric", "access": 1, "unit": "W"},
        {"name": "energy", "type": "numeric", "access": 1, "unit": "kWh"},
        {"name": "power_outage_memory", "type": "enum", "access": 3, "category": "config", "values": ["on", "off", "restore"]},
        {"name": "current_heating_setpoint", "type": "numeric", "access": 3, "unit": "°C", "value_min": 5, "value_max": 35, "value_step": 1},
        {"name": "calibration", "type": "numeric", "access": 3},
        {"name": "identify", "type": "enum", "access": 2, "values": ["identify"]},
        {"name": "action", "type": "enum", "access": 1, "values": ["single", "double"]},
        {"name": "child_lock", "type": "binary", "access": 3, "category": "config"},
        {"type": "numeric", "access": 1},
        {"name": "note", "type": "text", "access": 1},
    ]
    specs = by_key(exposes)
    assert len(specs) == 9  # identify is write-only, the nameless expose is skipped
    assert "identify" not in specs
    assert specs["power"].device_class == "power"


def test_enum_read_only_is_sensor_without_state_class():
    s = by_key([{"name": "status", "type": "enum", "access": 1, "values": ["a", "b"]}])["status"]
    assert s.platform == "sensor" and s.state_class is None and s.options == ()


def test_config_and_diagnostic_categories():
    specs = by_key(
        [
            {"name": "a", "type": "numeric", "access": 1, "category": "diagnostic"},
            {"name": "b", "type": "numeric", "access": 3, "category": "config"},
            {"name": "c", "type": "numeric", "access": 1, "category": "config"},  # HA allows config only when settable
            {"name": "d", "type": "numeric", "access": 1, "category": "other"},
            {"name": "e", "type": "numeric", "access": 1},
        ]
    )
    assert specs["a"].entity_category == "diagnostic"
    assert specs["b"].entity_category == "config"
    assert specs["c"].entity_category == "diagnostic"
    assert specs["d"].entity_category is None
    assert specs["e"].entity_category is None


# --- light (test_light) ------------------------------------------------------------------------------------


LAMP = [
    {"name": "state", "type": "binary", "access": 3},
    {"name": "brightness", "type": "numeric", "access": 3, "value_min": 0, "value_max": 254},
    {"name": "color_temp", "type": "numeric", "access": 3, "unit": "mired", "value_min": 250, "value_max": 454},
]


def test_light_color_temp_and_xy():
    specs = by_key(LAMP)
    assert list(specs) == ["light"]  # state / brightness / color_temp are not also emitted on their own
    lt = specs["light"]
    assert lt.platform == "light" and lt.name is None
    assert lt.keys == {"state": "state", "brightness": "brightness", "color_temp": "color_temp"}
    assert lt.extra["brightness_max"] == 254
    assert (lt.extra["min_mireds"], lt.extra["max_mireds"]) == (250, 454)
    assert lt.extra["color_modes"] == ("color_temp",)

    # xy from color_x/color_y (axes consumed), hs from hue/saturation; the converter carries the pairs on
    # color_xy / color_hs, the keys the MQTT path uses.
    rgb = by_key(
        [
            {"name": "state", "type": "binary", "access": 3},
            {"name": "brightness", "type": "numeric", "access": 3},
            {"name": "color_x", "type": "numeric", "access": 3},
            {"name": "color_y", "type": "numeric", "access": 3},
            {"name": "hue", "type": "numeric", "access": 3},
            {"name": "saturation", "type": "numeric", "access": 3},
            {"name": "color_mode", "type": "enum", "access": 1, "values": ["hs", "xy", "color_temp"]},
        ]
    )
    assert set(rgb) == {"light", "color_mode"}  # light + color_mode sensor
    lt = rgb["light"]
    assert lt.keys == {"state": "state", "brightness": "brightness", "color_xy": "color_xy", "color_hs": "color_hs"}
    assert lt.extra["brightness_max"] == 254
    assert "min_mireds" not in lt.extra
    assert lt.extra["color_modes"] == ("xy", "hs")

    # a definition that names the pair itself, whatever type it gave it
    xy_only = by_key(
        [
            {"name": "state", "type": "binary", "access": 3},
            {"name": "brightness", "type": "numeric", "access": 3},
            {"name": "color_xy", "type": "numeric", "access": 3},
        ]
    )
    assert list(xy_only) == ["light"]
    assert xy_only["light"].keys["color_xy"] == "color_xy" and "color_hs" not in xy_only["light"].keys
    assert xy_only["light"].extra["color_modes"] == ("xy",)

    # color_temp + xy together
    both = by_key(LAMP + [{"name": "color_xy", "type": "numeric", "access": 3}])
    assert both["light"].extra["color_modes"] == ("color_temp", "xy")


def test_light_hs():
    specs = by_key(
        [
            {"name": "state", "type": "binary", "access": 3},
            {"name": "brightness", "type": "numeric", "access": 3, "value_max": 100},
            {"name": "hue", "type": "numeric", "access": 3},
            {"name": "saturation", "type": "numeric", "access": 3},
        ]
    )
    assert list(specs) == ["light"]  # hue / saturation are consumed
    lt = specs["light"]
    assert lt.keys == {"state": "state", "brightness": "brightness", "color_hs": "color_hs"}
    assert lt.extra["brightness_max"] == 100
    assert lt.extra["color_modes"] == ("hs",)
    # a named pair alone
    named = by_key(
        [
            {"name": "state", "type": "binary", "access": 3},
            {"name": "brightness", "type": "numeric", "access": 3},
            {"name": "color_hs", "type": "numeric", "access": 3},
        ]
    )
    assert list(named) == ["light"] and named["light"].extra["color_modes"] == ("hs",)


def test_light_brightness_only():
    lt = by_key(
        [
            {"name": "state", "type": "binary", "access": 3},
            {"name": "brightness", "type": "numeric", "access": 3},
        ]
    )["light"]
    assert lt.extra["color_modes"] == ("brightness",)  # HA: brightness is only ever the sole mode
    assert lt.extra["brightness_max"] == 254  # no range: the default scale


def test_light_per_channel():
    # A light per channel (a 2-gang dimmer), each on its own keys; a channel with no brightness stays a switch, a
    # setting that starts with brightness stays a number.
    gangs = [
        {"name": "state_l1", "type": "binary", "access": 3},
        {"name": "brightness_l1", "type": "numeric", "access": 3, "value_min": 0, "value_max": 254},
        {"name": "color_temp_l1", "type": "numeric", "access": 3, "unit": "mired", "value_min": 153, "value_max": 370},
        {"name": "state_l2", "type": "binary", "access": 3},
        {"name": "brightness_l2", "type": "numeric", "access": 3, "value_min": 0, "value_max": 100},
        {"name": "state_l3", "type": "binary", "access": 3},
        {"name": "brightness_min_1", "type": "numeric", "access": 3},
    ]
    specs = by_key(gangs)
    assert list(specs) == ["light_l1", "light_l2", "state_l3", "brightness_min_1"]
    l1 = specs["light_l1"]
    assert l1.platform == "light" and l1.name == "Light l1"
    assert l1.keys == {"state": "state_l1", "brightness": "brightness_l1", "color_temp": "color_temp_l1"}
    assert l1.extra["min_mireds"] == 153 and "color_xy" not in l1.keys
    l2 = specs["light_l2"]
    assert l2.extra["brightness_max"] == 100 and "color_temp" not in l2.keys
    assert specs["state_l3"].platform == "switch"
    assert specs["brightness_min_1"].platform == "number"

    # Any channel name pairs by structure (Dymera 046677585235: top / bottom).
    dymera = by_key(
        [
            {"name": "state_top", "type": "binary", "access": 3},
            {"name": "brightness_top", "type": "numeric", "access": 3, "value_min": 0, "value_max": 254},
            {"name": "color_temp_top", "type": "numeric", "access": 3, "unit": "mired", "value_min": 153, "value_max": 500},
            {"name": "state_bottom", "type": "binary", "access": 3},
            {"name": "brightness_bottom", "type": "numeric", "access": 3, "value_min": 0, "value_max": 254},
        ]
    )
    assert list(dymera) == ["light_top", "light_bottom"]
    assert dymera["light_top"].name == "Light top"
    assert dymera["light_top"].keys["color_temp"] == "color_temp_top"
    assert dymera["light_bottom"].keys["brightness"] == "brightness_bottom"


def test_light_not_for_config_brightness():
    # A relay next to a display brightness setting is no light (Slacky OS_Thermostat), nor is a bare state next to a
    # config brightness.
    slacky = by_key(
        [
            {"name": "state_1", "type": "binary", "access": 3},
            {"name": "state_2", "type": "binary", "access": 3},
            {"name": "brightness_1", "type": "numeric", "access": 3, "category": "config", "value_min": 0, "value_max": 8},
            {"name": "brightness_2", "type": "numeric", "access": 3, "category": "config", "value_min": 0, "value_max": 8},
        ]
    )
    assert len(slacky) == 4
    assert "light_1" not in slacky and "light_2" not in slacky
    assert slacky["state_1"].platform == "switch"
    assert slacky["brightness_1"].platform == "number" and slacky["brightness_1"].entity_category == "config"
    relay = by_key(
        [
            {"name": "state", "type": "binary", "access": 3},
            {"name": "brightness", "type": "numeric", "access": 3, "category": "config"},
        ]
    )
    assert len(relay) == 2 and "light" not in relay and relay["state"].platform == "switch"


# --- climate (test_climate) --------------------------------------------------------------------------------


TRV = [
    {"name": "local_temperature", "type": "numeric", "access": 1, "unit": "°C"},
    {"name": "current_heating_setpoint", "type": "numeric", "access": 3, "unit": "°C", "value_min": 5, "value_max": 35, "value_step": 1},
    {"name": "system_mode", "type": "enum", "access": 3, "values": ["off", "heat", "auto", "emergency_heating"]},
    {"name": "preset", "type": "enum", "access": 3, "values": ["none", "manual", "schedule"]},
    {"name": "running_state", "type": "enum", "access": 1, "values": ["idle", "heat"]},
    {"name": "fan_mode", "type": "enum", "access": 3, "values": ["low", "high", "auto"]},
    {"name": "local_temperature_calibration", "type": "numeric", "access": 3, "category": "config", "value_min": -5, "value_max": 5},
    {"name": "child_lock", "type": "binary", "access": 3, "category": "config"},
    {"name": "battery", "type": "numeric", "access": 1, "unit": "%", "category": "diagnostic"},
]


def test_climate_composition():
    specs = by_key(TRV)
    # climate + calibration + child_lock + battery; the six climate parts are consumed
    assert set(specs) == {"climate", "local_temperature_calibration", "child_lock", "battery"}
    c = specs["climate"]
    assert c.platform == "climate" and c.name is None
    assert c.keys == {
        "current": "local_temperature",
        "target": "current_heating_setpoint",
        "mode": "system_mode",
        "preset": "preset",
        "action": "running_state",
        "fan": "fan_mode",
    }
    assert c.unit == "°C"
    # system_mode values that are HA hvac words, in HA's word order; emergency_heating is not one
    assert c.extra["hvac_modes"] == ("auto", "off", "heat")
    assert c.extra["presets"] == ("manual", "schedule")  # "none" is HA's reserved word
    assert c.extra["fan_modes"] == ("low", "high", "auto")
    assert (c.extra["min_temp"], c.extra["max_temp"], c.extra["temp_step"]) == (5, 35, 1)


def test_climate_heater_without_mode_switch():
    # no mode switch, binary running_state, setpoint in Fahrenheit
    c = by_key(
        [
            {"name": "local_temperature", "type": "numeric", "access": 1},
            {"name": "occupied_heating_setpoint", "type": "numeric", "access": 3, "unit": "°F"},
            {"name": "running_state", "type": "binary", "access": 1},
        ]
    )["climate"]
    assert c.keys == {"current": "local_temperature", "target": "occupied_heating_setpoint", "action": "running_state"}
    assert c.extra["hvac_modes"] == ("heat",)  # a heater with no mode switch: always heating
    assert c.unit == "°F"
    for k in ("presets", "fan_modes", "min_temp", "max_temp", "temp_step"):
        assert k not in c.extra


def test_climate_needs_local_temperature_and_settable_setpoint():
    only_sp = by_key([{"name": "current_heating_setpoint", "type": "numeric", "access": 3}])
    assert list(only_sp) == ["current_heating_setpoint"] and only_sp["current_heating_setpoint"].platform == "number"
    ro_sp = by_key(
        [
            {"name": "local_temperature", "type": "numeric", "access": 1},
            {"name": "current_heating_setpoint", "type": "numeric", "access": 1},
        ]
    )
    assert set(ro_sp) == {"local_temperature", "current_heating_setpoint"}
    assert all(s.platform == "sensor" for s in ro_sp.values())


# --- cover (test_cover_lock_fan) ---------------------------------------------------------------------------


def test_cover_position_and_tilt():
    specs = by_key(
        [
            {"name": "state", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]},
            {"name": "position", "type": "numeric", "access": 3, "unit": "%", "value_min": 0, "value_max": 100},
            {"name": "tilt", "type": "numeric", "access": 3, "value_min": 0, "value_max": 100},
            {"name": "moving", "type": "enum", "access": 1, "values": ["UP", "DOWN", "STOP"]},
        ]
    )
    assert set(specs) == {"cover", "moving"}  # cover + moving sensor
    cv = specs["cover"]
    assert cv.platform == "cover" and cv.name is None
    assert cv.keys == {"state": "state", "position": "position", "tilt": "tilt"}
    assert (cv.extra["open"], cv.extra["close"], cv.extra["stop"]) == ("OPEN", "CLOSE", "STOP")
    assert (cv.extra["position_open"], cv.extra["position_closed"]) == (100, 0)
    assert (cv.extra["tilt_min"], cv.extra["tilt_max"]) == (0, 100)
    assert specs["moving"].platform == "sensor"

    # position only
    only_pos = by_key([{"name": "position", "type": "numeric", "access": 3, "unit": "%"}])["cover"]
    assert only_pos.keys == {"position": "position"}
    assert "open" not in only_pos.extra

    # a state enum without STOP
    no_stop = by_key([{"name": "state", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE"]}])["cover"]
    assert no_stop.keys == {"state": "state"}
    assert no_stop.extra["open"] == "OPEN" and no_stop.extra.get("stop") is None


def test_cover_state_words_and_lookalikes():
    # a legacy Tuya curtain motor: z2m's Cover state words, position and the `options` text
    tuya = by_key(
        [
            {"name": "state", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]},
            {"name": "position", "type": "numeric", "access": 3, "unit": "%"},
            {"name": "options", "type": "text", "access": 3},
        ]
    )
    assert set(tuya) == {"cover", "options"}
    assert tuya["cover"].keys == {"state": "state", "position": "position"}
    # lower-case words make a position-only cover and a select
    lower = by_key(
        [
            {"name": "state", "type": "enum", "access": 3, "values": ["open", "stop", "close"]},
            {"name": "position", "type": "numeric", "access": 3, "unit": "%"},
        ]
    )
    assert lower["cover"].keys == {"position": "position"} and lower["state"].platform == "select"
    # a select named state that is not a cover stays a select
    sel = by_key([{"name": "state", "type": "enum", "access": 3, "values": ["a", "b"]}])
    assert list(sel) == ["state"] and sel["state"].platform == "select"


def test_cover_per_channel():
    wiser = by_key(
        [
            {"name": "state_l1", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]},
            {"name": "position_l1", "type": "numeric", "access": 7, "unit": "%", "value_min": 0, "value_max": 100},
            {"name": "transition_l1", "type": "numeric", "access": 7, "unit": "s", "value_min": 0, "value_max": 300},
            {"name": "state_l2", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]},
            {"name": "position_l2", "type": "numeric", "access": 7, "unit": "%", "value_min": 0, "value_max": 100},
            {"name": "tilt_l2", "type": "numeric", "access": 3, "value_min": 0, "value_max": 90},
            {"name": "curtain_status_1", "type": "enum", "access": 1, "values": ["stop", "opening", "closing"]},
            {"name": "position_limit", "type": "numeric", "access": 3, "value_min": 0, "value_max": 100},
        ]
    )
    assert set(wiser) == {"cover_l1", "cover_l2", "transition_l1", "curtain_status_1", "position_limit"}
    c1, c2 = wiser["cover_l1"], wiser["cover_l2"]
    assert c1.platform == "cover" and c1.name == "Cover l1"
    assert c1.keys == {"state": "state_l1", "position": "position_l1"}
    assert c2.keys == {"state": "state_l2", "position": "position_l2", "tilt": "tilt_l2"}
    assert c2.extra["tilt_max"] == 90
    assert wiser["transition_l1"].platform == "number" and wiser["position_limit"].platform == "number"

    # Any channel name pairs by structure (Feibit TCUR218W-V1: top / bottom).
    feibit = by_key(
        [
            {"name": "state_top", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]},
            {"name": "position_top", "type": "numeric", "access": 3, "unit": "%", "value_min": 0, "value_max": 100},
            {"name": "tilt_top", "type": "numeric", "access": 3, "unit": "%", "value_min": 0, "value_max": 100},
            {"name": "state_bottom", "type": "enum", "access": 3, "values": ["OPEN", "CLOSE", "STOP"]},
            {"name": "position_bottom", "type": "numeric", "access": 3, "unit": "%", "value_min": 0, "value_max": 100},
            {"name": "tilt_bottom", "type": "numeric", "access": 3, "unit": "%", "value_min": 0, "value_max": 100},
        ]
    )
    assert list(feibit) == ["cover_top", "cover_bottom"]
    assert feibit["cover_top"].name == "Cover top"
    assert feibit["cover_top"].keys == {"state": "state_top", "position": "position_top", "tilt": "tilt_top"}
    assert feibit["cover_bottom"].keys["position"] == "position_bottom"

    # A position setting is no cover; nor is a position of a channel whose state is not a cover's.
    mixed = by_key(
        [
            {"name": "position_offset", "type": "numeric", "access": 3, "category": "config"},
            {"name": "position_top", "type": "numeric", "access": 3},
            {"name": "state_top", "type": "binary", "access": 3},
        ]
    )
    assert len(mixed) == 3 and "cover_offset" not in mixed and "cover_top" not in mixed

    # A channel position alone is a cover; the bare cover and a channel's sit side by side.
    side = by_key(
        [
            {"name": "position_left", "type": "numeric", "access": 3},
            {"name": "position", "type": "numeric", "access": 3},
        ]
    )
    assert set(side) == {"cover", "cover_left"} and side["cover_left"].keys == {"position": "position_left"}


# --- lock --------------------------------------------------------------------------------------------------


def test_lock_two_shapes():
    # binary lock_state, 1/0 both ways
    plain = by_key(
        [
            {"name": "lock_state", "type": "binary", "access": 3},
            {"name": "battery", "type": "numeric", "access": 1, "unit": "%"},
        ]
    )
    assert set(plain) == {"lock", "battery"}
    lk = plain["lock"]
    assert lk.platform == "lock" and lk.name is None
    assert lk.keys == {"state": "lock_state"}
    assert (lk.extra["lock"], lk.extra["unlock"], lk.extra["locked"]) == (1, 0, 1)

    # the zigbee2mqtt shape: LOCK / UNLOCK commands on `state`, the word on `lock_state`
    worded = by_key(
        [
            {"name": "state", "type": "enum", "access": 2, "values": ["LOCK", "UNLOCK"]},
            {"name": "lock_state", "type": "enum", "access": 1, "values": ["not_fully_locked", "locked", "unlocked"]},
            {"name": "action", "type": "enum", "access": 1, "values": ["lock", "unlock", "auto_lock"]},
        ]
    )
    assert set(worded) == {"lock", "action"}  # lock + action event
    lk = worded["lock"]
    assert lk.keys == {"state": "lock_state", "command": "state"}
    assert (lk.extra["lock"], lk.extra["unlock"], lk.extra["locked"]) == ("LOCK", "UNLOCK", "locked")
    assert worded["action"].platform == "event"

    # a worded lock_state with no command row stays a sensor
    ro = by_key([{"name": "lock_state", "type": "enum", "access": 1, "values": ["locked", "unlocked"]}])
    assert list(ro) == ["lock_state"] and ro["lock_state"].platform == "sensor"


# --- fan ---------------------------------------------------------------------------------------------------


def test_fan_state_and_mode_with_off():
    # fan with its own on/off and a speed list
    f1 = by_key(
        [
            {"name": "fan_state", "type": "binary", "access": 3},
            {"name": "fan_mode", "type": "enum", "access": 3, "values": ["low", "medium", "high", "auto"]},
        ]
    )
    assert list(f1) == ["fan"]
    f = f1["fan"]
    assert f.platform == "fan" and f.name is None
    assert f.keys == {"state": "fan_state", "mode": "fan_mode"}
    assert f.extra["presets"] == ("low", "medium", "high", "auto")
    assert (f.extra["on"], f.extra["off"]) == (1, 0)

    # the mode word carries the power: "off" and "on"
    f2 = by_key([{"name": "fan_mode", "type": "enum", "access": 3, "values": ["off", "low", "medium", "high", "on"]}])
    assert list(f2) == ["fan"]
    f = f2["fan"]
    assert f.keys == {"state": "fan_mode", "mode": "fan_mode"}
    assert (f.extra["on"], f.extra["off"]) == ("on", "off")
    assert f.extra["presets"] == ("low", "medium", "high")

    # no "on" word: "auto" turns it on, else the first real speed
    auto = by_key([{"name": "fan_mode", "type": "enum", "access": 3, "values": ["off", "low", "auto"]}])["fan"]
    assert auto.extra["on"] == "auto"
    first = by_key([{"name": "fan_mode", "type": "enum", "access": 3, "values": ["off", "low", "high"]}])["fan"]
    assert first.extra["on"] == "low"

    # no "off" word and no on/off expose: not a fan, stays a select
    sel = by_key([{"name": "fan_mode", "type": "enum", "access": 3, "values": ["low", "high"]}])
    assert list(sel) == ["fan_mode"] and sel["fan_mode"].platform == "select"

    # a binary fan_mode is the switch
    b = by_key([{"name": "fan_mode", "type": "binary", "access": 3}])["fan"]
    assert b.keys == {"state": "fan_mode"} and b.extra["presets"] == ()


def test_fan_speed_of_a_thermostat_is_not_a_fan():
    # The climate takes fan_mode, so no fan is built on it; a fan_state then stays a switch of its own.
    specs = by_key(TRV + [{"name": "fan_state", "type": "binary", "access": 3}])
    assert specs["climate"].keys["fan"] == "fan_mode"
    assert "fan" not in specs and specs["fan_state"].platform == "switch"
    assert "fan" not in by_key(TRV)


# --- action: event + device triggers -----------------------------------------------------------------------


def test_action_enum_is_event_and_triggers():
    remote = by_key(
        [
            {"name": "action", "type": "enum", "access": 1, "values": ["single", "double", "hold", "1_long press"]},
            {"name": "battery", "type": "numeric", "access": 1, "unit": "%"},
        ]
    )
    ev = remote["action"]
    assert ev.platform == "event" and ev.keys == {"value": "action"}
    assert ev.options == ("single", "double", "hold", "1_long press")
    assert device_triggers(list(remote.values())) == [
        ("action", "single"),
        ("action", "double"),
        ("action", "hold"),
        ("action", "1_long press"),
    ]


def test_no_triggers_for_other_enums():
    # None for a settable enum (a select), another read-only enum (a sensor), or an action with no values.
    other = by_key(
        [
            {"name": "mode", "type": "enum", "access": 3, "values": ["a", "b"]},
            {"name": "status", "type": "enum", "access": 1, "values": ["a", "b"]},
        ]
    )
    assert device_triggers(list(other.values())) == []
    bare = by_key([{"name": "action", "type": "enum", "access": 1}])
    assert bare["action"].platform == "sensor"
    assert device_triggers(list(bare.values())) == []
    # a settable action is a select, not an event
    assert by_key([{"name": "action", "type": "enum", "access": 3, "values": ["x"]}])["action"].platform == "select"


# --- multi-gang, robustness, caps --------------------------------------------------------------------------


def test_multi_gang_state_l1_l2():
    specs = by_key(
        [
            {"name": "state_l1", "type": "binary", "access": 7},
            {"name": "state_l2", "type": "binary", "access": 7},
        ]
    )
    assert list(specs) == ["state_l1", "state_l2"]
    assert all(s.platform == "switch" for s in specs.values())
    assert specs["state_l1"].keys == {"state": "state_l1"} and specs["state_l2"].keys == {"state": "state_l2"}
    assert specs["state_l1"].name == "State l1"


def test_binary_value_on_off_come_from_the_expose():
    specs = by_key(
        [
            {"name": "state", "type": "binary", "access": 3, "value_on": "ON", "value_off": "OFF"},
            {"name": "contact", "type": "binary", "access": 1, "value_on": False, "value_off": True},
            {"name": "plain", "type": "binary", "access": 3},
        ]
    )
    assert (specs["state"].value_on, specs["state"].value_off) == ("ON", "OFF")
    assert (specs["contact"].value_on, specs["contact"].value_off) == (False, True)
    assert (specs["plain"].value_on, specs["plain"].value_off) == (None, None)


def test_unknown_type_ignored():
    assert build_entities([{"name": "x", "type": "mystery", "access": 1}]) == []
    odd = [
        {"name": "x", "type": "composite", "access": 1},
        {"name": "", "type": "numeric", "access": 1},
        {"name": "y", "access": 1},
        "not an object",
        None,
        {"name": 5, "type": "numeric", "access": 1},
        {"name": "z", "type": "numeric", "access": 1, "unit": 7, "values": "nope", "value_min": "lo"},
    ]
    specs = build_entities(odd)
    assert [s.key for s in specs] == ["z"]
    assert specs[0].unit is None and specs[0].options == ()


def test_bad_input_is_empty():
    assert build_entities([]) == []
    assert build_entities(None) == []  # type: ignore[arg-type]
    assert build_entities({"name": "state"}) == []  # type: ignore[arg-type]


def test_write_only_exposes_make_no_entity():
    # no state to show: identify and effect triggers stay commands
    assert build_entities([{"name": "identify", "type": "enum", "access": 2, "values": ["identify"]}]) == []
    assert build_entities([{"name": "ping", "type": "binary", "access": 0}]) == []


@pytest.mark.parametrize(
    "key",
    [
        "action_code",
        "pin_code",
        "unlock_door",
        "unlock_door_with_timeout",
        "ephemeral_pin_code",
        "admin_code",
        "last_added_user_code",
        "rfid_code",
        "card_code",
        "integration_code",
        "pin_code_l1",  # on one endpoint
    ],
)
def test_pins_make_no_entity(key: str):
    # Home Assistant would keep the code in its history.
    for type_, access in (("text", 1), ("text", 7), ("numeric", 1), ("numeric", 7)):
        assert build_entities([{"name": key, "type": type_, "access": access}]) == []


def test_keys_that_only_look_like_pins_keep_their_entity():
    names = ["action_source_name", "pin_codes", "pin_code_"]
    assert set(by_key([{"name": n, "type": "text", "access": 1} for n in names])) == set(names)


def test_only_first_128_exposes_read():
    assert MAX_EXPOSES == 128
    # the registry's longest list (102) plus a supplement's 16 reaches HA whole
    longest = [{"name": f"measurement_{i}", "type": "numeric", "access": 1} for i in range(102 + 16)]
    assert len(build_entities(longest)) == 118
    past = [{"name": f"m{i:03d}", "type": "numeric", "access": 1} for i in range(MAX_EXPOSES + 6)]
    specs = build_entities(past)
    assert len(specs) == MAX_EXPOSES
    keys = {s.key for s in specs}
    assert f"m{MAX_EXPOSES - 1:03d}" in keys and f"m{MAX_EXPOSES:03d}" not in keys


def test_specs_are_frozen():
    spec = by_key([{"name": "temperature", "type": "numeric", "access": 1, "unit": "°C"}])["temperature"]
    with pytest.raises(AttributeError):
        spec.key = "other"  # type: ignore[misc]
