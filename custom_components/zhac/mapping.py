# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""A device's exposes -> Home Assistant entity specs.

A port of the hub's MQTT-discovery mapper (zhac-components ha_bridge/ha_discovery.cpp: read_expose, humanize, the class
tables and build_device's compositions, in the same order), minus everything MQTT: topics, templates, availability and
the payload cap. The decisions are the same, so a device looks the same through this integration as through MQTT
discovery, but for one thing: a keypad's or lock's PIN is no entity here (is_pin). Pure Python: no Home Assistant
imports.

Compositions, in this order, each consuming the exposes it uses:
  climate  <- local_temperature + a writable heating setpoint (+ system_mode, preset, running_state, fan_mode)
  light    <- writable state + brightness (+ color_temp, colour pairs), the device's own and one per channel
  cover    <- writable position and/or a state enum spoken in OPEN / CLOSE (+ tilt), own and per channel
  lock     <- writable binary lock_state, or state LOCK / UNLOCK + a worded lock_state
  fan      <- fan_state, or a fan_mode with "off" (+ preset modes)
Everything else becomes the single entity its type implies; an enum "action" with values is an event.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

MAX_EXPOSES = 128  # the first 128 valid exposes are read (ha_discovery kMaxExposes)

_ACCESS_STATE = 0b001  # publishes (z2m access bits, as zhc_adapter emits them)
_ACCESS_SET = 0b010

# Read-only numeric -> sensor device_class, only for the units Home Assistant accepts with that class.
# (key, device_class, units, state_class)
_SENSOR_CLASSES: tuple[tuple[str, str, tuple[str, ...], str], ...] = (
    ("temperature", "temperature", ("°C", "°F"), "measurement"),
    ("local_temperature", "temperature", ("°C", "°F"), "measurement"),
    ("device_temperature", "temperature", ("°C", "°F"), "measurement"),
    ("humidity", "humidity", ("%",), "measurement"),
    ("soil_moisture", "moisture", ("%",), "measurement"),
    ("pressure", "pressure", ("hPa", "kPa", "Pa", "mbar", "bar", "psi"), "measurement"),
    ("illuminance", "illuminance", ("lx",), "measurement"),
    ("illuminance_lux", "illuminance", ("lx",), "measurement"),
    ("power", "power", ("W", "kW"), "measurement"),
    ("energy", "energy", ("Wh", "kWh", "MWh"), "total_increasing"),
    ("voltage", "voltage", ("V", "mV"), "measurement"),
    ("current", "current", ("A", "mA"), "measurement"),
    ("battery", "battery", ("%",), "measurement"),
    ("co2", "carbon_dioxide", ("ppm",), "measurement"),
    ("pm25", "pm25", ("µg/m³",), "measurement"),
    ("pm10", "pm10", ("µg/m³",), "measurement"),
)

# Read-only binary -> binary_sensor device_class, for the key and each of its channels. (key, device_class, inverted)
# `inverted`: ZHAC follows zigbee2mqtt, where contact=true means CLOSED, while HA's door class reads "on" as OPEN.
_BINARY_CLASSES: tuple[tuple[str, str, bool], ...] = (
    ("contact", "door", True),
    ("occupancy", "occupancy", False),
    ("presence", "presence", False),
    ("water_leak", "moisture", False),
    ("smoke", "smoke", False),
    ("gas", "gas", False),
    ("carbon_monoxide", "carbon_monoxide", False),
    ("tamper", "tamper", False),
    ("battery_low", "battery", False),
    ("vibration", "vibration", False),
)

# Keypad and lock PINs, which the hub pushes to its local clients with the press (zcl_attribute.h kZclSecretKeys).
_PIN_KEYS = (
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
)

# Home Assistant's own hvac mode words; anything else in a device's system_mode list cannot be a climate mode.
_HVAC_MODES = ("auto", "off", "cool", "heat", "dry", "fan_only")


@dataclass(frozen=True, slots=True)
class EntitySpec:
    platform: str  # sensor binary_sensor switch number select text event light climate cover lock fan
    key: str  # unique per device; unique_id suffix; same key ha_discovery uses in zhac_<ieee>_<key>
    name: str | None  # humanized like ha::humanize(); None = the device's main entity
    keys: Mapping[str, str]  # role -> expose property
    device_class: str | None = None
    unit: str | None = None  # a climate's: its temperature unit
    state_class: str | None = None
    entity_category: str | None = None  # "config" | "diagnostic" | None
    options: tuple[str, ...] = ()  # select options; event types; nothing else
    native_min: float | None = None
    native_max: float | None = None
    native_step: float | None = None
    value_on: Any = None  # binary exposes: the expose's value_on / value_off
    value_off: Any = None
    inverted: bool = False  # contact: zigbee2mqtt true = closed, HA door "on" = open
    extra: Mapping[str, Any] = field(default_factory=dict)


# The hub's support level of a device (device.get `support`), as a sensor of its own: not an expose, so build_entities
# never makes it; the hub adds it to a device that reports a level.
SUPPORT_SPEC = EntitySpec(platform="sensor", key="support", name="Support", keys={}, entity_category="diagnostic")


@dataclass(slots=True)
class _Expose:
    name: str
    type: str
    access: int
    unit: str | None
    category: str | None
    values: list[Any]
    vmin: float | None
    vmax: float | None
    vstep: float | None
    value_on: Any
    value_off: Any
    used: bool = False

    @property
    def settable(self) -> bool:
        return bool(self.access & _ACCESS_SET)

    @property
    def publishes(self) -> bool:
        return bool(self.access & _ACCESS_STATE)

    @property
    def has_values(self) -> bool:
        return len(self.values) > 0

    def has_value(self, word: str) -> bool:
        return any(isinstance(v, str) and v == word for v in self.values)


def _str(v: Any) -> str | None:
    return v if isinstance(v, str) else None


def _num(v: Any) -> float | None:
    return v if isinstance(v, int | float) and not isinstance(v, bool) else None


def _read_expose(o: Any) -> _Expose | None:
    """One expose, or None when it has no name or type (the hub skips those)."""
    if not isinstance(o, Mapping):
        return None
    name, type_ = _str(o.get("name")), _str(o.get("type"))
    if not name or type_ is None:
        return None
    access = o.get("access")
    values = o.get("values")
    return _Expose(
        name=name,
        type=type_,
        access=access if isinstance(access, int) and not isinstance(access, bool) and access >= 0 else 0,
        unit=_str(o.get("unit")),
        category=_str(o.get("category")),
        values=values if isinstance(values, list) else [],
        vmin=_num(o.get("value_min")),
        vmax=_num(o.get("value_max")),
        vstep=_num(o.get("value_step")),
        value_on=o.get("value_on"),
        value_off=o.get("value_off"),
    )


def is_pin(key: Any) -> bool:
    """zcl_attr_key_is_secret: a PIN's key itself, or on one endpoint (`<key>_<label>`, any label but an empty one)."""
    return isinstance(key, str) and any(
        key == pin or (key.startswith(f"{pin}_") and len(key) > len(pin) + 1) for pin in _PIN_KEYS
    )


def _humanize(key: str) -> str:
    s = key.replace("_", " ")
    return s[:1].upper() + s[1:]


def _channel(key: str, base: str) -> int:
    """zcl_attr_key_channel: which channel of the property `base` is `key`? -1 when it is something else.

    0 for `base` itself; n for `<base>_<n>`, `_l<n>`, `_alarm_<n>` (n: 1 to 3 digits); 1 for `_left`, 2 for `_right`.
    """
    if not key.startswith(base):
        return -1
    s = key[len(base) :]
    if not s:
        return 0
    if s[0] != "_":
        return -1
    s = s[1:]
    if s == "left":
        return 1
    if s == "right":
        return 2
    if s.startswith("alarm_"):
        s = s[6:]
    elif s.startswith("l"):
        s = s[1:]
    if not 1 <= len(s) <= 3 or not (s.isascii() and s.isdigit()):
        return -1
    return int(s)


def _options(e: _Expose, drop: str | None = None) -> tuple[str, ...]:
    return tuple(v for v in e.values if isinstance(v, str) and v != drop)


def _category(e: _Expose) -> str | None:
    if e.category == "diagnostic":
        return "diagnostic"
    if e.category == "config":  # HA allows "config" only on entities you can change
        return "config" if e.settable else "diagnostic"
    return None


def _suffix(e: _Expose, base: str) -> str | None:
    """`base_<s>`'s s, else None."""
    return e.name[len(base) + 1 :] if e.name.startswith(base + "_") and len(e.name) > len(base) + 1 else None


def _climate(
    lt: _Expose,
    sp: _Expose,
    mode: _Expose | None,
    preset: _Expose | None,
    running: _Expose | None,
    fan: _Expose | None,
) -> EntitySpec:
    keys = {"current": lt.name, "target": sp.name}
    extra: dict[str, Any] = {}
    if sp.vmin is not None:
        extra["min_temp"] = sp.vmin
    if sp.vmax is not None:
        extra["max_temp"] = sp.vmax
    if sp.vstep is not None and sp.vstep > 0:
        extra["temp_step"] = sp.vstep
    modes: tuple[str, ...] = ()
    if mode and mode.settable and mode.has_values:
        modes = tuple(m for m in _HVAC_MODES if mode.has_value(m))
    if modes and mode:
        keys["mode"] = mode.name
    extra["hvac_modes"] = modes or ("heat",)  # a heater with no mode switch: always heating
    if preset and preset.settable and preset.has_values:
        keys["preset"] = preset.name
        extra["presets"] = _options(preset, "none")  # "none" is HA's reserved word
    if running and running.publishes:  # device words (or 1/0 for a binary running_state)
        keys["action"] = running.name
    if fan and fan.settable and fan.has_values:
        keys["fan"] = fan.name
        extra["fan_modes"] = _options(fan)
    unit = "°F" if sp.unit and "F" in sp.unit else "°C"
    return EntitySpec("climate", "climate", None, keys, unit=unit, extra=extra)


def _light(
    key: str,
    state: _Expose,
    bri: _Expose,
    ct: _Expose | None,
    xy: bool,
    hs: bool,
) -> EntitySpec:
    keys = {"state": state.name, "brightness": bri.name}
    extra: dict[str, Any] = {"brightness_max": bri.vmax if bri.vmax is not None and bri.vmax > 0 else 254}
    modes: list[str] = []
    if ct:
        keys["color_temp"] = ct.name
        if ct.vmin is not None:
            extra["min_mireds"] = ct.vmin
        if ct.vmax is not None:
            extra["max_mireds"] = ct.vmax
        modes.append("color_temp")
    # `xy` / `hs`: the device speaks colour; the converter carries the pairs on the keys color_xy ("x,y") and
    # color_hs ("h,s"), whichever exposes the definition lists (color_x/color_y, hue/saturation, or the pair itself).
    if xy:
        keys["color_xy"] = "color_xy"
        modes.append("xy")
    if hs:
        keys["color_hs"] = "color_hs"
        modes.append("hs")
    # HA: brightness (like onoff) is only ever the sole supported mode.
    extra["color_modes"] = tuple(modes) or ("brightness",)
    return EntitySpec(
        "light",
        key,
        None if key == "light" else _humanize(key),
        keys,
        value_on=state.value_on,
        value_off=state.value_off,
        extra=extra,
    )


def _cover(key: str, pos: _Expose | None, state: _Expose | None, tilt: _Expose | None) -> EntitySpec:
    keys: dict[str, str] = {}
    extra: dict[str, Any] = {}
    if state:
        keys["state"] = state.name
        extra["open"], extra["close"] = "OPEN", "CLOSE"
        if state.has_value("STOP"):
            extra["stop"] = "STOP"
    if pos:
        keys["position"] = pos.name
        extra["position_open"] = pos.vmax if pos.vmax is not None else 100
        extra["position_closed"] = pos.vmin if pos.vmin is not None else 0
    if tilt:
        keys["tilt"] = tilt.name
        extra["tilt_min"] = tilt.vmin if tilt.vmin is not None else 0
        extra["tilt_max"] = tilt.vmax if tilt.vmax is not None else 100
    return EntitySpec("cover", key, None if key == "cover" else _humanize(key), keys, extra=extra)


def _lock(e: _Expose) -> EntitySpec:
    """Binary `lock_state`, 1/0 both ways."""
    extra = {"lock": 1, "unlock": 0, "locked": 1}
    return EntitySpec("lock", "lock", None, {"state": e.name}, extra=extra)


def _lock_worded(command: _Expose, reported: _Expose) -> EntitySpec:
    """The zigbee2mqtt shape: LOCK / UNLOCK commands on `state`, the reported word on `lock_state`."""
    # `command` is a role beyond the table: the key to write when it differs from the one read (`state`).
    keys = {"state": reported.name, "command": command.name}
    extra = {"lock": "LOCK", "unlock": "UNLOCK", "locked": "locked"}
    return EntitySpec("lock", "lock", None, keys, extra=extra)


def _fan(power: _Expose | None, modes: _Expose | None) -> EntitySpec:
    """`power`: the on/off expose (fan_state, or a binary fan_mode); None when the enum fan_mode carries "off" itself."""
    keys: dict[str, str] = {}
    extra: dict[str, Any] = {}
    if power:
        keys["state"] = power.name
        extra["on"], extra["off"] = 1, 0
    elif modes:
        # The mode word doubles as the power switch: "off", or "on" / "auto" / the first real speed for on.
        on = next((w for w in ("on", "auto") if modes.has_value(w)), None)
        if on is None:
            on = next((v for v in _options(modes) if v != "off"), None)
        keys["state"] = modes.name
        extra["on"], extra["off"] = on, "off"
    presets = tuple(v for v in _options(modes) if v not in ("off", "on")) if modes else ()
    extra["presets"] = presets
    if modes and presets:
        keys["mode"] = modes.name
    return EntitySpec("fan", "fan", None, keys, extra=extra)


def _single(e: _Expose) -> EntitySpec | None:
    """The one entity an expose implies on its own, or None for a type nothing maps."""
    # A device whose main job is "state" (a plug, a relay) is that entity.
    name = None if e.name == "state" else _humanize(e.name)
    cat = _category(e)
    if e.type == "binary":
        if e.settable:
            return EntitySpec(
                "switch", e.name, name, {"state": e.name}, entity_category=cat, value_on=e.value_on, value_off=e.value_off
            )
        device_class, inverted = None, False
        for base, cls, inv in _BINARY_CLASSES:  # each channel of a key is its own entity of the key's class
            if _channel(e.name, base) >= 0:
                device_class, inverted = cls, inv
                break
        return EntitySpec(
            "binary_sensor",
            e.name,
            name,
            {"value": e.name},
            device_class=device_class,
            entity_category=cat,
            value_on=e.value_on,
            value_off=e.value_off,
            inverted=inverted,
        )
    if e.type == "numeric":
        unit = e.unit or None
        keys = {"value": e.name}
        if e.settable:
            if e.vmin is not None and e.vmax is not None and e.vmax > e.vmin:
                lo, hi, extra = e.vmin, e.vmax, {}
            else:  # range unknown: don't let HA's default 0..100 reject values
                lo, hi, extra = -1_000_000, 1_000_000, {"mode": "box"}
            step = e.vstep if e.vstep is not None and e.vstep > 0 else None
            return EntitySpec(
                "number",
                e.name,
                name,
                keys,
                unit=unit,
                entity_category=cat,
                native_min=lo,
                native_max=hi,
                native_step=step,
                extra=extra,
            )
        device_class, state_class = None, "measurement"
        for base, cls, units, scls in _SENSOR_CLASSES:  # the key or a channel of it (temperature_l1, power_2)
            if _channel(e.name, base) >= 0 and e.unit in units:
                device_class, state_class = cls, scls
                break
        return EntitySpec(
            "sensor", e.name, name, keys, device_class=device_class, unit=unit, state_class=state_class, entity_category=cat
        )
    if e.type == "enum":
        keys = {"value": e.name}
        if e.settable and e.has_values:
            return EntitySpec("select", e.name, name, keys, entity_category=cat, options=_options(e))
        # Button and remote presses: an event fires on every press, where a sensor would miss two "single" in a row.
        if e.name == "action" and e.has_values:
            return EntitySpec("event", e.name, name, keys, entity_category=cat, options=_options(e))
        return EntitySpec("sensor", e.name, name, keys, entity_category=cat)
    if e.type == "text":
        return EntitySpec("text" if e.settable else "sensor", e.name, name, {"value": e.name}, entity_category=cat)
    return None


def build_entities(exposes: list[Mapping[str, Any]]) -> list[EntitySpec]:
    """Every entity spec for one device's exposes, compositions first, then the rest in expose order."""
    if not isinstance(exposes, list | tuple):
        return []
    ex: list[_Expose] = []
    for o in exposes:
        if len(ex) == MAX_EXPOSES:
            break
        if (e := _read_expose(o)) is not None:
            ex.append(e)

    def find(name: str, type_: str) -> _Expose | None:
        return next((e for e in ex if e.name == name and e.type == type_), None)

    def find_settable(name: str, type_: str) -> _Expose | None:
        e = find(name, type_)
        return e if e and e.settable else None

    def find_any(name: str) -> _Expose | None:
        return next((e for e in ex if e.name == name), None)

    def use(*es: _Expose | None) -> None:
        for e in es:
            if e:
                e.used = True

    out: list[EntitySpec] = []

    # Thermostat: a measured temperature and a writable heating setpoint.
    lt = find("local_temperature", "numeric")
    sp = find_settable("current_heating_setpoint", "numeric") or find_settable("occupied_heating_setpoint", "numeric")
    fan_mode = find("fan_mode", "enum")
    if lt and sp:
        mode, preset = find("system_mode", "enum"), find("preset", "enum")
        running = find("running_state", "enum") or find("running_state", "binary")
        fan = fan_mode if fan_mode and fan_mode.settable else None
        out.append(_climate(lt, sp, mode, preset, running, fan))
        use(lt, sp, mode, preset, running, fan)

    # A light and a cover are the device's own (state, position) or one channel's: one entity each, on that channel's
    # keys. `sfx` "" is the device's own, else the channel. A channel is found by structure, its keys pairing on one
    # suffix whatever it is (state_l1 + brightness_l1, state_top + position_top): an endpoint label has any shape.
    def key(base: str, sfx: str) -> str:
        return f"{base}_{sfx}" if sfx else base

    # state + brightness (+ color_temp), all writable, is a dimmable light. A brightness or state with a category
    # (config, diagnostic) is a setting, not a lamp's: Slacky OS_Thermostat pairs a relay's state_1 with its display's
    # brightness_1. Colour: the device's own light only.
    def light_of(sfx: str) -> None:
        st, br = find(key("state", sfx), "binary"), find(key("brightness", sfx), "numeric")
        if not (st and br and st.settable and br.settable) or st.category is not None or br.category is not None:
            return
        ct = find_settable(key("color_temp", sfx), "numeric")
        cx = cy = cxy = hue = sat = chs = None
        if not sfx:
            cx, cy = find_settable("color_x", "numeric"), find_settable("color_y", "numeric")
            cxy = find_any("color_xy")
            hue, sat = find_settable("hue", "numeric"), find_settable("saturation", "numeric")
            chs = find_any("color_hs")
        xy, hs = bool((cx and cy) or cxy), bool((hue and sat) or chs)
        out.append(_light(key("light", sfx), st, br, ct, xy, hs))
        use(st, br, ct)
        if xy:
            use(cx, cy, cxy)
        if hs:
            use(hue, sat, chs)

    light_of("")
    for e in ex:
        if (s := _suffix(e, "state")) and not e.used and e.type == "binary":
            light_of(s)

    # Cover: a writable position, and/or a state enum spoken in OPEN / CLOSE. A channel's state in those words anchors
    # it whatever its suffix; a channel's position alone only with _channel's suffix (position_l1), as a setting may
    # start with position too.
    def cover_of(sfx: str) -> None:
        pos = find_settable(key("position", sfx), "numeric")
        cs = find(key("state", sfx), "enum")
        if cs and not (cs.has_value("OPEN") and cs.has_value("CLOSE")):
            cs = None
        if pos and pos.used:  # a channel is met by its position and by its state: one cover
            pos = None
        if cs and cs.used:
            cs = None
        if not pos and not cs:
            return
        tilt = find_settable(key("tilt", sfx), "numeric")
        out.append(_cover(key("cover", sfx), pos, cs, tilt))
        use(pos, cs, tilt)

    cover_of("")
    for e in ex:
        if e.used:
            continue
        s, p = _suffix(e, "state"), _suffix(e, "position")
        if s and e.type == "enum" and e.has_value("OPEN") and e.has_value("CLOSE"):
            cover_of(s)
        elif p and _channel(e.name, "position") > 0:
            cover_of(p)

    if lk := find_settable("lock_state", "binary"):
        out.append(_lock(lk))
        use(lk)
    elif (ls := find("lock_state", "enum")) is not None:
        cmd = find_settable("state", "enum")
        if ls.publishes and cmd and cmd.has_value("LOCK") and cmd.has_value("UNLOCK"):
            out.append(_lock_worded(cmd, ls))
            use(ls, cmd)

    # Fan, unless the fan speed already belongs to a thermostat above.
    if not (fan_mode and fan_mode.used):
        power = find_settable("fan_state", "binary") or find_settable("fan_mode", "binary")
        modes = fan_mode if fan_mode and fan_mode.settable and fan_mode.has_values else None
        if power or (modes and modes.has_value("off")):
            out.append(_fan(power, modes))
            use(power, modes)

    for e in ex:
        # Write-only exposes (identify, effect triggers) have no state to show. A PIN must not become a state: Home
        # Assistant keeps every state in its history.
        if e.used or not e.publishes or is_pin(e.name):
            continue
        if (spec := _single(e)) is not None:
            out.append(spec)
    return out


def device_triggers(specs: list[EntitySpec]) -> list[tuple[str, str]]:
    """One ("action", value) device trigger per press value of an event spec (empty values skipped)."""
    return [("action", v) for s in specs if s.platform == "event" for v in s.options if v]
