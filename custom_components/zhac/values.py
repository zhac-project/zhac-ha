# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Hub values <-> Home Assistant values, the same conversions the hub's MQTT path makes.

Through MQTT discovery Home Assistant talks in payloads: ha_discovery.cpp's config fixes the words (payload_on/off
"1"/"0", brightness_scale, the mired range, the xy/hs topics, the climate action template, the cover/lock/fan
words), `command_value_json` turns a command payload into a JSON number, bool or string, `state_payload` a state
into a payload (a bool is "1"/"0"; nothing for null, an object or an array), and `ws_bridge_attr_set` hands the JSON
value to the device's converter. This module does the same for the WebSocket API's `device.attr.set` (the value is
what the hub ends up with either way) and for the attribute values the hub reports. Pure Python: no Home Assistant
imports, so it needs neither a venv nor a running hub.

Value shapes the hub takes over `device.attr.set` (device_cmd_json.cpp `device_cmd_value_from_json`): a bool, an int,
a float or a string; an object or an array only as its JSON text. So a colour is a string, never a list:
`color_xy` "x,y" (CIE 1931) and `color_hs` "h,s" (0-360, 0-100), `parse_pair` in _shared.cpp (`tz_color`).

Home Assistant words: brightness 0-255, colour temperature in kelvin (the hub's is mireds; both ways
floor(1e6 / x), as HA's util), cover position and tilt 0-100 (the hub's range is the expose's:
position_closed..position_open, tilt_min..tilt_max).

Roles are the keys of `EntitySpec.keys` (mapping.py); a role a spec does not have is a ValueError.
"""

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .mapping import EntitySpec

_DECIMAL = re.compile(r"-?\d+(?:\.\d*)?")  # command_value_json's "plain decimal number"
_ON_OFF = {"on": True, "true": True, "1": True, "off": False, "false": False, "0": False}
# The action template of ha_discovery.cpp's climate: m.get(value, value), the value being the payload text.
_ACTION = {"heat": "heating", "cool": "cooling", "fan": "fan", "dry": "drying", "1": "heating", "0": "idle"}
_HVAC_ACTIONS = frozenset({"off", "heating", "cooling", "drying", "idle", "fan"})
# platform -> the one role set_values writes (a text writes its exact string itself, text.py)
_WRITABLE = {"switch": "state", "number": "value", "select": "value"}


# --- the payload rules ---------------------------------------------------------------------------------------


def _number(value: Any) -> int | float | None:
    """A JSON number, or a plain decimal in text, as the hub reads it: an int when whole, else a float; else None."""
    if isinstance(value, str):
        s = value.strip()
        if not _DECIMAL.fullmatch(s):
            return None
        value = float(s) if "." in s else int(s)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        if value.is_integer():  # "21.0" reaches the integer-only setters as 21
            return int(value)
    return value


def _text(value: Any) -> str | None:
    """state_payload: the text the MQTT path publishes for a JSON value; None where it publishes nothing."""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, str):
        return value
    n = _number(value)
    return None if n is None else str(n)


def _command_value(text: str) -> int | float | bool | str:
    """command_value_json: a payload is a number, true / false, or else a string (control characters dropped)."""
    if not isinstance(text, str):
        raise ValueError(f"expected text, got {text!r}")  # noqa: TRY004  (a ValueError, as every bad value here)
    s = text.strip()
    if (n := _number(s)) is not None:
        return n
    if s in ("true", "false"):
        return s == "true"
    return "".join(c for c in s if c >= " ")


def _key(spec: EntitySpec, role: str) -> str:
    try:
        return spec.keys[role]
    except KeyError:
        raise ValueError(f"{spec.platform} {spec.key!r} has no {role!r} role") from None


def _attr(spec: EntitySpec, attrs: Mapping[str, Any], role: str) -> Any:
    key = spec.keys.get(role)
    return None if key is None else attrs.get(key)


def _word(value: Any, allowed: tuple[str, ...]) -> str | None:
    text = _text(value)
    return text if text in allowed else None


def _pair(value: Any) -> tuple[float, float] | None:
    """The hub's "a,b" colour string as two floats."""
    if not isinstance(value, str):
        return None
    parts = value.split(",")
    try:
        a, b = (float(p) for p in parts)
    except ValueError:  # not numbers, or not two of them
        return None
    return (a, b) if math.isfinite(a) and math.isfinite(b) else None


def _pair_text(pair: tuple[float, float]) -> str:
    a, b = pair
    return f"{float(a)},{float(b)}"  # Home Assistant's default "{{ x }},{{ y }}" template


def _percent(value: Any, lo: float, hi: float) -> int | None:
    """A hub value in the range `lo` (0 %) .. `hi` (100 %) as Home Assistant's 0-100, to the nearest percent.

    HA's MQTT cover floors here (ranged_value_to_percentage), so a position it set reads back one low for about half
    of the percentages in a wide range; rounding reads back what was set (`_ranged`'s inverse), and is at most 1 above
    HA's number.
    """
    n = _number(value)
    if n is None or hi == lo:
        return None
    return min(max(round(100 * (n - lo) / (hi - lo)), 0), 100)


def _ranged(percent: float, lo: float, hi: float) -> int:
    """Home Assistant's 0-100 as a hub value in `lo` .. `hi`: HA's own order of operations, which decides the .5s."""
    return round(min(max(percent, 0), 100) * (hi - lo) / 100 + lo)


# --- simple platforms ----------------------------------------------------------------------------------------


def _convention(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return {1: True, 0: False}.get(value)
    if isinstance(value, str):
        return _ON_OFF.get(value.strip().casefold())
    return None


def _same(value: Any, ref: Any) -> bool:
    if isinstance(value, str) and isinstance(ref, str):
        return value.casefold() == ref.casefold()
    return bool(value == ref)  # True == 1, False == 0


def is_on(spec: EntitySpec, value: Any) -> bool | None:
    """A binary value as on / off; None when it is neither (or missing). `inverted` is applied once, at the end.

    The spec's value_on / value_off decide first; the hub's exposes carry none today, and a value they do not match
    falls back to the convention: true / 1 / "on" / "true" is on, false / 0 / "off" / "false" is off.
    """
    if value is None:
        return None
    if spec.value_on is not None and _same(value, spec.value_on):
        on = True
    elif spec.value_off is not None and _same(value, spec.value_off):
        on = False
    else:
        on = _convention(value)
    return on if on is None or not spec.inverted else not on


def native_value(spec: EntitySpec, value: Any) -> Any:
    """A sensor, number, select, text or event value as Home Assistant wants it; None where state_payload sends none.

    A numeric sensor or a number gets a number (None if the value is no number); everything else gets the payload
    text: a bool is "1" / "0", a number its digits.
    """
    numeric = spec.platform == "number" or (
        spec.platform == "sensor" and bool(spec.state_class or spec.device_class or spec.unit)
    )
    if numeric:
        return _number(int(value) if isinstance(value, bool) else value)
    return _text(value)


def set_values(spec: EntitySpec, role: str, value: Any) -> dict[str, Any]:
    """One write of a switch ("state": a bool), number or select ("value") as {expose: hub value}.

    A switch is payload_on / payload_off "1" / "0": the numbers 1 and 0 (ha_discovery ignores the expose's
    value_on / value_off for commands). A number is an int when whole. A select option goes through
    command_value_json, so an option like "1" arrives as the number 1, as it does over MQTT.
    """
    if _WRITABLE.get(spec.platform) != role or role not in spec.keys:
        raise ValueError(f"{spec.platform} {spec.key!r} has no writable {role!r} role")
    if spec.platform == "switch":
        if not isinstance(value, bool):
            raise ValueError(f"a switch takes a bool, got {value!r}")
        wire: Any = int(value)
    elif spec.platform == "number":
        wire = _number(value)
        if wire is None:
            raise ValueError(f"a number takes a number, got {value!r}")
    else:
        wire = _command_value(value)
    return {spec.keys[role]: wire}


# --- light ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LightState:
    on: bool | None
    brightness: int | None  # 0-255
    color_mode: str | None  # "color_temp" | "xy" | "hs" | "brightness"
    color_temp_kelvin: int | None
    xy: tuple[float, float] | None
    hs: tuple[float, float] | None


def light_state(spec: EntitySpec, attrs: Mapping[str, Any]) -> LightState:
    """A light from the hub's attributes. The mode is the hub's own `color_mode` when the light supports it."""
    scale = spec.extra.get("brightness_max", 254)
    modes = spec.extra.get("color_modes") or ("brightness",)
    mode = attrs.get("color_mode")
    brightness = _number(_attr(spec, attrs, "brightness"))
    mired = _number(_attr(spec, attrs, "color_temp"))
    return LightState(
        on=is_on(spec, _attr(spec, attrs, "state")),
        brightness=None if brightness is None else min(round(brightness / scale * 255), 255),
        color_mode=mode if mode in modes else modes[0],
        color_temp_kelvin=math.floor(1_000_000 / mired) if mired and mired > 0 else None,
        xy=_pair(_attr(spec, attrs, "color_xy")),
        hs=_pair(_attr(spec, attrs, "color_hs")),
    )


def light_on_values(
    spec: EntitySpec,
    *,
    brightness: int | None = None,
    color_temp_kelvin: int | None = None,
    xy: tuple[float, float] | None = None,
    hs: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Turn a light on, with what is given. Style first, then payload_on (HA's on_command_type "last").

    Brightness is round(ha * brightness_max / 255), kept within 1..brightness_max (never rounded down to off).
    """
    values: dict[str, Any] = {}
    if brightness is not None:
        top = int(spec.extra.get("brightness_max", 254))
        values[_key(spec, "brightness")] = min(max(round(brightness * top / 255), 1), top)
    if color_temp_kelvin is not None:
        if color_temp_kelvin <= 0:
            raise ValueError(f"colour temperature must be above 0 K, got {color_temp_kelvin}")
        values[_key(spec, "color_temp")] = math.floor(1_000_000 / color_temp_kelvin)
    if xy is not None:
        values[_key(spec, "color_xy")] = _pair_text(xy)
    if hs is not None:
        values[_key(spec, "color_hs")] = _pair_text(hs)
    values[_key(spec, "state")] = 1
    return values


def light_off_values(spec: EntitySpec) -> dict[str, Any]:
    return {_key(spec, "state"): 0}


# --- climate -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ClimateState:
    current: float | None
    target: float | None
    hvac_mode: str | None
    hvac_action: str | None
    preset: str | None
    fan_mode: str | None


def _float(value: Any) -> float | None:
    n = _number(value)
    return None if n is None else float(n)


def climate_state(spec: EntitySpec, attrs: Mapping[str, Any]) -> ClimateState:
    """A climate from the hub's attributes; a word Home Assistant has no use for (or the spec does not list) is None."""
    modes = spec.extra.get("hvac_modes", ())
    # A heater with no mode switch is always heating (its only mode).
    mode = _word(_attr(spec, attrs, "mode"), modes) if "mode" in spec.keys else (modes[0] if modes else None)
    action = _text(_attr(spec, attrs, "action"))
    action = _ACTION.get(action, action) if action is not None else None
    return ClimateState(
        current=_float(_attr(spec, attrs, "current")),
        target=_float(_attr(spec, attrs, "target")),
        hvac_mode=mode,
        hvac_action=action if action in _HVAC_ACTIONS else None,
        preset=_word(_attr(spec, attrs, "preset"), spec.extra.get("presets", ())),
        fan_mode=_word(_attr(spec, attrs, "fan"), spec.extra.get("fan_modes", ())),
    )


def climate_values(
    spec: EntitySpec,
    *,
    target: float | None = None,
    hvac_mode: str | None = None,
    preset: str | None = None,
    fan_mode: str | None = None,
) -> dict[str, Any]:
    values: dict[str, Any] = {}
    if target is not None:
        number = _number(target)
        if number is None:
            raise ValueError(f"a setpoint is a number, got {target!r}")
        values[_key(spec, "target")] = number
    if hvac_mode is not None:
        if hvac_mode not in spec.extra.get("hvac_modes", ()):
            raise ValueError(f"climate {spec.key!r} has no mode {hvac_mode!r}")
        if "mode" in spec.keys:  # a heater with no mode switch is always heating: nothing to send
            values[spec.keys["mode"]] = hvac_mode
    if preset is not None:
        if preset not in spec.extra.get("presets", ()):  # "none" included: only a device that lists it has it
            raise ValueError(f"climate {spec.key!r} has no preset {preset!r}")
        values[_key(spec, "preset")] = _command_value(preset)
    if fan_mode is not None:
        if fan_mode not in spec.extra.get("fan_modes", ()):
            raise ValueError(f"climate {spec.key!r} has no fan mode {fan_mode!r}")
        values[_key(spec, "fan")] = _command_value(fan_mode)
    return values


# --- cover ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CoverState:
    position: int | None  # 0 closed .. 100 open
    tilt: int | None
    is_closed: bool | None
    is_opening: bool | None
    is_closing: bool | None


def cover_state(spec: EntitySpec, attrs: Mapping[str, Any], was_closed: bool | None = None) -> CoverState:
    """A cover from the hub's attributes.

    Closed, as HA's MQTT cover with both topics has it: the state word (OPEN / CLOSE) decides, a stop by the position
    (closed at 0), and a word that says nothing leaves it to the position. A stop with no position says nothing of
    where the cover is: `was_closed`, what it showed before, stays (None when it showed nothing).
    """
    ex = spec.extra
    position = _percent(_attr(spec, attrs, "position"), ex.get("position_closed", 0), ex.get("position_open", 100))
    tilt = _percent(_attr(spec, attrs, "tilt"), ex.get("tilt_min", 0), ex.get("tilt_max", 100))
    word = (_text(_attr(spec, attrs, "state")) or "").casefold()
    closed = {"close": True, "closed": True, "open": False}.get(word)
    if closed is None and position is not None:
        closed = position == 0
    elif closed is None and word in ("stop", "stopped"):
        closed = was_closed
    # Home Assistant's default state_opening / state_closing words; the config sets no others.
    opening, closing = (word == "opening", word == "closing") if word else (None, None)
    return CoverState(position, tilt, closed, opening, closing)


def cover_values(
    spec: EntitySpec, *, command: str | None = None, position: int | None = None, tilt: int | None = None
) -> dict[str, Any]:
    """`command` open / close / stop is the state expose's word (OPEN / CLOSE / STOP); position and tilt are 0-100."""
    values: dict[str, Any] = {}
    ex = spec.extra
    if command is not None:
        word = ex.get(command) if command in ("open", "close", "stop") else None
        if word is None:  # no state expose (position only) or no STOP word: Home Assistant's MQTT cover has none either
            raise ValueError(f"cover {spec.key!r} cannot {command!r}")
        values[_key(spec, "state")] = word
    if position is not None:
        values[_key(spec, "position")] = _ranged(position, ex.get("position_closed", 0), ex.get("position_open", 100))
    if tilt is not None:
        values[_key(spec, "tilt")] = _ranged(tilt, ex.get("tilt_min", 0), ex.get("tilt_max", 100))
    return values


# --- lock and fan --------------------------------------------------------------------------------------------


def lock_state(spec: EntitySpec, attrs: Mapping[str, Any]) -> bool | None:
    """True = locked. The binary shape is 1 / 0, the zigbee2mqtt shape the words "locked" / "unlocked"."""
    locked = _text(spec.extra.get("locked", 1))
    unlocked = "0" if locked == "1" else "unlocked"
    text = _text(_attr(spec, attrs, "state"))
    if text is None:
        return None
    return True if text == locked else False if text == unlocked else None


def lock_values(spec: EntitySpec, lock: bool) -> dict[str, Any]:
    """1 / 0 on the binary `lock_state`; "LOCK" / "UNLOCK" on the `command` key (`state`) of the worded shape."""
    key = spec.keys.get("command") or _key(spec, "state")
    return {key: spec.extra.get("lock" if lock else "unlock", 1 if lock else 0)}


def fan_state(spec: EntitySpec, attrs: Mapping[str, Any]) -> tuple[bool | None, str | None]:
    """(on, preset). With its own on/off expose, 1 / 0; else the mode word is the power: any word but "off" is on."""
    text = _text(_attr(spec, attrs, "state"))
    if text is None:
        on = None
    elif spec.extra.get("off") == 0:
        on = True if text == "1" else False if text == "0" else None
    else:
        on = text != spec.extra.get("off")
    return on, _word(_attr(spec, attrs, "mode"), spec.extra.get("presets", ()))


def fan_values(spec: EntitySpec, *, on: bool | None = None, preset: str | None = None) -> dict[str, Any]:
    """Power, then the preset: where one expose is both (a fan_mode with "off"), the preset's word is the power on."""
    values: dict[str, Any] = {}
    if on is not None:
        word = spec.extra.get("on" if on else "off")
        if word is None:
            raise ValueError(f"fan {spec.key!r} has no word to switch {'on' if on else 'off'} with")
        values[_key(spec, "state")] = word
    if preset is not None:
        values[_key(spec, "mode")] = _command_value(preset)
    return values
