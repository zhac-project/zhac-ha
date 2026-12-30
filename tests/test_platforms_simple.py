# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The simple platforms (sensor, binary_sensor, switch, number, select, text, event) on a fake hub."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from fake_hub import FakeHub, device_row, until
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.zhac.const import DOMAIN, EVENT_ACTION
from custom_components.zhac.mapping import SUPPORT_SPEC
from custom_components.zhac.sensor import ZhacSupportSensor

pytestmark = pytest.mark.usefixtures("enable_custom_integrations", "unload_entries")

SetupFn = Callable[[MockConfigEntry], Awaitable[None]]

IEEE_A = "0x00124B0001000001"
IEEE_B = "0x00124B0001000002"
HEX_A = "00124b0001000001"
HEX_B = "00124b0001000002"
GAPS = [{"reason": "unmapped_cluster", "ep": 1, "cluster": 1794}]


def numeric(name: str, access: int = 1, **fields: Any) -> dict[str, Any]:
    return {"name": name, "type": "numeric", "access": access, **fields}


def binary(name: str, access: int = 1) -> dict[str, Any]:
    return {"name": name, "type": "binary", "access": access}


def enum(name: str, values: list[str], access: int = 1) -> dict[str, Any]:
    return {"name": name, "type": "enum", "access": access, "values": values}


def entity_id(hass: HomeAssistant, domain: str, hex_: str, key: str) -> str:
    found = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{hex_}_{key}")
    assert found is not None, f"no {domain} entity {hex_}_{key}"
    return found


def get_state(hass: HomeAssistant, eid: str) -> State:
    state = hass.states.get(eid)
    assert state is not None, eid
    return state


async def start(
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    exposes: list[dict[str, Any]],
    attrs: dict[str, Any],
    name: str = "Probe",
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, name, exposes=exposes, attrs=attrs)
    await setup_entry(config_entry)


async def test_sensor_state_and_class(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    exposes = [
        numeric("temperature", unit="°C"),
        numeric("energy", unit="kWh"),
        numeric("battery", unit="%", category="diagnostic"),
        enum("operating_mode", ["idle", "busy"]),
    ]
    attrs = {"temperature": 21.5, "energy": 3, "battery": True, "operating_mode": "idle"}
    await start(fake_hub, config_entry, setup_entry, exposes, attrs)

    temperature = get_state(hass, entity_id(hass, "sensor", HEX_A, "temperature"))
    assert temperature.state == "21.5"
    assert temperature.attributes["device_class"] == "temperature"
    assert temperature.attributes["unit_of_measurement"] == "°C"
    assert temperature.attributes["state_class"] == "measurement"
    energy = get_state(hass, entity_id(hass, "sensor", HEX_A, "energy"))
    assert (energy.state, energy.attributes["state_class"]) == ("3", "total_increasing")
    assert energy.attributes["device_class"] == "energy"
    battery_id = entity_id(hass, "sensor", HEX_A, "battery")
    assert er.async_get(hass).async_get(battery_id).entity_category == "diagnostic"  # type: ignore[union-attr]
    mode = get_state(hass, entity_id(hass, "sensor", HEX_A, "operating_mode"))
    assert mode.state == "idle"
    assert "unit_of_measurement" not in mode.attributes and "state_class" not in mode.attributes

    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "temperature", "value": 19.25})
    await until(lambda: get_state(hass, temperature.entity_id).state == "19.25")
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "temperature", "value": "n/a"})
    await until(lambda: get_state(hass, temperature.entity_id).state == "unknown")


async def test_binary_sensor_inverted_contact(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    # zigbee2mqtt (and the hub): contact true = closed. Home Assistant's door class: "on" = open.
    await start(
        fake_hub,
        config_entry,
        setup_entry,
        [binary("contact"), binary("water_leak"), binary("vendor_flag")],
        {"contact": True, "water_leak": False, "vendor_flag": 1},
    )
    contact = get_state(hass, entity_id(hass, "binary_sensor", HEX_A, "contact"))
    leak = get_state(hass, entity_id(hass, "binary_sensor", HEX_A, "water_leak"))
    flag = get_state(hass, entity_id(hass, "binary_sensor", HEX_A, "vendor_flag"))
    assert (contact.state, contact.attributes["device_class"]) == ("off", "door")
    assert (leak.state, leak.attributes["device_class"]) == ("off", "moisture")
    assert (flag.state, "device_class" in flag.attributes) == ("on", False)

    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "contact", "value": False})
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "water_leak", "value": True})
    await until(lambda: get_state(hass, contact.entity_id).state == "on")
    await until(lambda: get_state(hass, leak.entity_id).state == "on")


async def test_switch_turn_on_sends_value_on(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, [binary("state", 7)], {"state": False}, "Plug")
    switch = entity_id(hass, "switch", HEX_A, "state")
    assert switch == "switch.plug"  # the device's main entity is named like the device
    assert get_state(hass, switch).state == "off"

    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    assert fake_hub.calls == [("device.attr.set", {"ieee": IEEE_A, "values": {"state": 1}})]
    assert get_state(hass, switch).state == "off"  # the state is the hub's to report, not ours to guess
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "state", "value": True})
    await until(lambda: get_state(hass, switch).state == "on")

    await hass.services.async_call("switch", "turn_off", {"entity_id": switch}, blocking=True)
    assert fake_hub.calls[-1] == ("device.attr.set", {"ieee": IEEE_A, "values": {"state": 0}})


async def test_queued_command_does_not_flip_the_state(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, [binary("state", 7)], {"state": False}, "Plug")
    fake_hub.queued_ieee.add(IEEE_A)  # the hub queues the write: done later, confirmed by the device
    switch = entity_id(hass, "switch", HEX_A, "state")

    await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
    await hass.async_block_till_done()
    assert fake_hub.calls == [("device.attr.set", {"ieee": IEEE_A, "values": {"state": 1}})]
    assert get_state(hass, switch).state == "off"


async def test_hub_refusal_is_a_home_assistant_error(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, [binary("state", 7)], {"state": False}, "Plug")
    fake_hub.error_cmds["device.attr.set"] = "device busy"
    with pytest.raises(HomeAssistantError, match="device busy"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": entity_id(hass, "switch", HEX_A, "state")}, blocking=True
        )


async def test_number_set_value(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    exposes = [
        numeric("setpoint", 7, unit="°C", value_min=5, value_max=30, value_step=0.5),
        numeric("calibration", 7),  # no range known
    ]
    await start(fake_hub, config_entry, setup_entry, exposes, {"setpoint": 21, "calibration": -3})
    setpoint = get_state(hass, entity_id(hass, "number", HEX_A, "setpoint"))
    assert setpoint.state == "21"
    attrs = setpoint.attributes
    assert (attrs["min"], attrs["max"], attrs["step"], attrs["unit_of_measurement"]) == (5, 30, 0.5, "°C")
    assert attrs["mode"] == "auto"
    calibration = get_state(hass, entity_id(hass, "number", HEX_A, "calibration"))
    assert (calibration.state, calibration.attributes["mode"]) == ("-3", "box")
    assert (calibration.attributes["min"], calibration.attributes["max"]) == (-1_000_000, 1_000_000)

    await hass.services.async_call(
        "number", "set_value", {"entity_id": setpoint.entity_id, "value": 22.5}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {"entity_id": setpoint.entity_id, "value": 24.0}, blocking=True
    )
    assert fake_hub.calls == [
        ("device.attr.set", {"ieee": IEEE_A, "values": {"setpoint": 22.5}}),
        ("device.attr.set", {"ieee": IEEE_A, "values": {"setpoint": 24}}),  # whole numbers go as ints
    ]
    assert get_state(hass, setpoint.entity_id).state == "21"


async def test_select_option(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(
        fake_hub, config_entry, setup_entry, [enum("preset_mode", ["eco", "comfort", "1"], 7)], {"preset_mode": "eco"}
    )
    select = get_state(hass, entity_id(hass, "select", HEX_A, "preset_mode"))
    assert select.state == "eco"
    assert select.attributes["options"] == ["eco", "comfort", "1"]

    await hass.services.async_call(
        "select", "select_option", {"entity_id": select.entity_id, "option": "comfort"}, blocking=True
    )
    await hass.services.async_call(
        "select", "select_option", {"entity_id": select.entity_id, "option": "1"}, blocking=True
    )
    assert fake_hub.calls == [
        ("device.attr.set", {"ieee": IEEE_A, "values": {"preset_mode": "comfort"}}),
        ("device.attr.set", {"ieee": IEEE_A, "values": {"preset_mode": 1}}),  # as over MQTT: a number reads as one
    ]
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "preset_mode", "value": 1})
    await until(lambda: get_state(hass, select.entity_id).state == "1")
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "preset_mode", "value": "vacation"})
    await until(lambda: get_state(hass, select.entity_id).state == "unknown")  # not one of its options


async def test_text_set_value(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(
        fake_hub, config_entry, setup_entry, [{"name": "label", "type": "text", "access": 7}], {"label": "kitchen"}
    )
    text = entity_id(hass, "text", HEX_A, "label")
    assert get_state(hass, text).state == "kitchen"

    await hass.services.async_call("text", "set_value", {"entity_id": text, "value": "hall"}, blocking=True)
    assert fake_hub.calls == [("device.attr.set", {"ieee": IEEE_A, "values": {"label": "hall"}})]

    # More than Home Assistant's state limit: no state, and no error that would end the hub's listener.
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "label", "value": "x" * 300})
    await until(lambda: get_state(hass, text).state == "unknown")
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "label", "value": "garage"})
    await until(lambda: get_state(hass, text).state == "garage")


async def test_text_sends_exact_string(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(
        fake_hub, config_entry, setup_entry, [{"name": "label", "type": "text", "access": 7}], {"label": "kitchen"}
    )
    text = entity_id(hass, "text", HEX_A, "label")

    # A text is a text: no number or bool is made of it (that is for a select option, as over MQTT).
    for value in ("0001", "true"):
        await hass.services.async_call("text", "set_value", {"entity_id": text, "value": value}, blocking=True)
    assert fake_hub.calls == [
        ("device.attr.set", {"ieee": IEEE_A, "values": {"label": "0001"}}),
        ("device.attr.set", {"ieee": IEEE_A, "values": {"label": "true"}}),
    ]
    assert all(isinstance(call[1]["values"]["label"], str) for call in fake_hub.calls)


async def test_text_refuses_control_characters(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(
        fake_hub, config_entry, setup_entry, [{"name": "label", "type": "text", "access": 7}], {"label": "kitchen"}
    )
    text = entity_id(hass, "text", HEX_A, "label")

    # A raw control byte would be stored by the hub and written unescaped into its JSON, which no frame survives.
    for value in ("a\x1bb", "a\x01", "\x00", "a\x1d"):
        with pytest.raises(ServiceValidationError, match="control characters"):
            await hass.services.async_call("text", "set_value", {"entity_id": text, "value": value}, blocking=True)
    assert fake_hub.calls == []  # none of them reached the hub

    # Tab, newline and carriage return are fine, and the string goes as entered.
    for value in ("line1\nline2", "a\tb", "a\r\nb"):
        await hass.services.async_call("text", "set_value", {"entity_id": text, "value": value}, blocking=True)
    assert [call[1]["values"]["label"] for call in fake_hub.calls] == ["line1\nline2", "a\tb", "a\r\nb"]


async def test_event_entity_fires_on_action_push(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, [enum("action", ["single", "double"])], {"action": ""}, "Remote")
    bus_events = async_capture_events(hass, EVENT_ACTION)
    event = entity_id(hass, "event", HEX_A, "action")
    assert get_state(hass, event).state == "unknown"  # nothing pressed yet
    assert get_state(hass, event).attributes["event_types"] == ["single", "double"]
    ha_device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HEX_A), config_entry.entry_id)
    assert ha_device is not None

    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "single"})
    await until(lambda: get_state(hass, event).attributes["event_type"] == "single")
    assert get_state(hass, event).state != "unknown"
    assert [e.data for e in bus_events] == [
        {"device_id": ha_device.id, "ieee": IEEE_A, "key": "action", "action": "single"}
    ]

    # The press being over (an empty value) is not a press.
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": ""})
    # A word the device did not list: no event on the entity (HA would refuse it), the bus event still tells.
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "triple"})
    await until(lambda: len(bus_events) == 2)
    assert bus_events[1].data["action"] == "triple"
    assert get_state(hass, event).attributes["event_type"] == "single"

    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "double"})
    await until(lambda: get_state(hass, event).attributes["event_type"] == "double")
    assert len(bus_events) == 3


async def test_a_keypad_code_never_reaches_home_assistant(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    exposes = [enum("action", ["disarm"]), {"name": "action_code", "type": "text", "access": 1}]
    await start(fake_hub, config_entry, setup_entry, exposes, {"action": "", "action_code": "90817263"}, "Keypad")
    bus_events = async_capture_events(hass, MATCH_ALL)
    event = entity_id(hass, "event", HEX_A, "action")

    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action_code", "value": "90817264"})
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "disarm"})
    await until(lambda: get_state(hass, event).attributes["event_type"] == "disarm")

    seen = " ".join(str(state.as_dict()) for state in hass.states.async_all())
    seen += " ".join(str(e.data) for e in bus_events)
    assert "disarm" in seen  # the press itself is there
    assert "90817263" not in seen and "90817264" not in seen


async def test_entities_unavailable_when_hub_drops(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    fast_reconnect: None,
) -> None:
    await start(
        fake_hub,
        config_entry,
        setup_entry,
        [numeric("temperature", unit="°C"), binary("state", 7)],
        {"temperature": 20, "state": True},
        "Plug",
    )
    hub = config_entry.runtime_data
    sensor, switch = entity_id(hass, "sensor", HEX_A, "temperature"), entity_id(hass, "switch", HEX_A, "state")
    assert (get_state(hass, sensor).state, get_state(hass, switch).state) == ("20", "on")

    fake_hub.silent_cmds.add("status.get")  # the hub is back at once, but its snapshot never ends
    await fake_hub.drop_clients()
    await until(lambda: not hub.connected)
    assert (get_state(hass, sensor).state, get_state(hass, switch).state) == ("unavailable", "unavailable")
    fake_hub.silent_cmds.clear()
    await until(lambda: hub.connected)
    await until(lambda: get_state(hass, sensor).state == "20" and get_state(hass, switch).state == "on")


async def test_device_offline_makes_entities_unavailable(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(
        fake_hub,
        config_entry,
        setup_entry,
        [numeric("temperature", unit="°C"), binary("contact"), enum("action", ["single"])],
        {"temperature": 20, "contact": True},
    )
    ids = [
        entity_id(hass, "sensor", HEX_A, "temperature"),
        entity_id(hass, "binary_sensor", HEX_A, "contact"),
        entity_id(hass, "event", HEX_A, "action"),
    ]
    assert all(get_state(hass, eid).state != "unavailable" for eid in ids)

    await fake_hub.push("attr.bulk", [{"ieee": IEEE_A, "offline": True}])
    await until(lambda: all(get_state(hass, eid).state == "unavailable" for eid in ids))
    await fake_hub.push("attr.bulk", [{"ieee": IEEE_A, "offline": False}])
    await until(lambda: all(get_state(hass, eid).state != "unavailable" for eid in ids))


async def test_new_device_entities_created(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, [numeric("temperature", unit="°C")], {"temperature": 20}, "Old")
    fake_hub.devices[IEEE_B] = device_row(
        IEEE_B,
        "New",
        exposes=[numeric("humidity", unit="%"), binary("state", 7), binary("contact"), enum("action", ["single"])],
        attrs={"humidity": 55, "state": True, "contact": False},
    )
    await fake_hub.push("device.added", {"ieee": IEEE_B})

    registry = er.async_get(hass)
    await until(lambda: registry.async_get_entity_id("event", DOMAIN, f"{HEX_B}_action") is not None)
    assert get_state(hass, entity_id(hass, "sensor", HEX_B, "humidity")).state == "55"
    assert get_state(hass, entity_id(hass, "switch", HEX_B, "state")).state == "on"
    assert get_state(hass, entity_id(hass, "binary_sensor", HEX_B, "contact")).state == "on"  # open
    new_device = dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HEX_B), config_entry.entry_id)
    assert new_device is not None and new_device.name == "New"
    assert len(er.async_entries_for_device(registry, new_device.id)) == 4

    await fake_hub.push("device.removed", {"ieee": IEEE_B})
    await until(lambda: not er.async_entries_for_device(registry, new_device.id))
    await until(lambda: hass.states.get("sensor.new_humidity") is None)
    assert dr.async_get(hass).async_get_device_by_identifier((DOMAIN, HEX_B), config_entry.entry_id) is None
    assert hass.states.get(entity_id(hass, "sensor", HEX_A, "temperature")) is not None  # the other device stays


async def test_updated_device_adds_and_drops_entities(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    exposes = [numeric("temperature", unit="°C"), numeric("humidity", unit="%"), enum("mode", ["a", "b"], 7)]
    await start(fake_hub, config_entry, setup_entry, exposes, {"temperature": 20, "humidity": 40, "mode": "a"}, "Probe")
    registry = er.async_get(hass)
    temperature = entity_id(hass, "sensor", HEX_A, "temperature")
    humidity = entity_id(hass, "sensor", HEX_A, "humidity")
    registered_before = registry.async_get(temperature)
    assert registered_before is not None
    mode = entity_id(hass, "select", HEX_A, "mode")
    assert get_state(hass, mode).attributes["options"] == ["a", "b"]

    # The hub is read again (a reconnect, or a device.added for a known device) with other exposes.
    fake_hub.devices[IEEE_A]["exposes"] = [
        numeric("temperature", unit="°C"),
        numeric("battery", unit="%"),
        enum("mode", ["a", "b", "c"], 7),
    ]
    fake_hub.devices[IEEE_A]["attrs"] = {"temperature": 20, "battery": 88, "mode": "c"}
    await fake_hub.push("device.added", {"ieee": IEEE_A})

    await until(lambda: registry.async_get_entity_id("sensor", DOMAIN, f"{HEX_A}_battery") is not None)
    battery = entity_id(hass, "sensor", HEX_A, "battery")
    await until(lambda: get_state(hass, battery).state == "88")
    await until(lambda: hass.states.get(humidity) is None)
    assert registry.async_get(humidity) is None  # removed from the registry, not left as a ghost
    registered_after = registry.async_get(temperature)
    assert registered_after is not None and registered_after.id == registered_before.id  # the rest stays
    assert get_state(hass, temperature).state == "20"
    await until(lambda: get_state(hass, mode).attributes["options"] == ["a", "b", "c"])  # and follows the new exposes
    assert get_state(hass, mode).state == "c"


async def test_a_reply_without_exposes_keeps_the_entities(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    await start(fake_hub, config_entry, setup_entry, [numeric("temperature", unit="°C")], {"temperature": 20})
    registry = er.async_get(hass)
    temperature = entity_id(hass, "sensor", HEX_A, "temperature")
    registry.async_update_entity(temperature, name="Kitchen")  # the user's own name must survive

    # The hub leaves `exposes` out of device.get when it is short of memory: the device keeps what it had.
    del fake_hub.devices[IEEE_A]["exposes"]
    fake_hub.devices[IEEE_A]["attrs"] = {"temperature": 21}
    await fake_hub.push("device.added", {"ieee": IEEE_A})
    await until(lambda: get_state(hass, temperature).state == "21")
    await hass.async_block_till_done()
    registered = registry.async_get(temperature)
    assert registered is not None and registered.name == "Kitchen"

    # An empty list is the hub's word: the device has no exposes now.
    fake_hub.devices[IEEE_A]["exposes"] = []
    await fake_hub.push("device.added", {"ieee": IEEE_A})
    await until(lambda: registry.async_get(temperature) is None)


async def test_duplicate_unique_id_is_skipped_with_a_warning(
    hass: HomeAssistant,
    fake_hub: FakeHub,
    config_entry: MockConfigEntry,
    setup_entry: SetupFn,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    # Two exposes of one name map to one key: the second must not be added (nor raise).
    await start(
        fake_hub,
        config_entry,
        setup_entry,
        [numeric("temperature", unit="°C"), numeric("temperature", unit="°F"), numeric("humidity", unit="%")],
        {"temperature": 20, "humidity": 40},
    )
    assert sorted(hass.states.async_entity_ids("sensor")) == ["sensor.probe_humidity", "sensor.probe_temperature"]
    assert get_state(hass, "sensor.probe_temperature").attributes["unit_of_measurement"] == "°C"  # the first one
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and f"{HEX_A}_temperature" in r.getMessage()]
    assert len(warnings) == 1


async def test_support_sensor_is_a_disabled_diagnostic(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A) | {"support": "generic_partial", "support_gaps": GAPS}
    await setup_entry(config_entry)

    entry = er.async_get(hass).async_get(entity_id(hass, "sensor", HEX_A, "support"))
    assert entry is not None
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert entry.entity_category == "diagnostic"


async def test_support_sensor_follows_device_get(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A) | {"support": "generic_partial", "support_gaps": GAPS}
    await setup_entry(config_entry)
    hub = config_entry.runtime_data
    sensor = ZhacSupportSensor(hub, hub.devices[HEX_A], SUPPORT_SPEC)
    assert sensor.native_value == "generic_partial"
    assert sensor.extra_state_attributes == {"gaps": GAPS}

    fake_hub.devices[IEEE_A] = device_row(IEEE_A) | {"support": "definition", "support_gaps": []}
    await fake_hub.push("device.added", {"ieee": IEEE_A})
    await until(lambda: sensor.native_value == "definition")
    assert sensor.extra_state_attributes == {"gaps": []}


async def test_no_support_sensor_without_support(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)  # an older hub, or a local device: no support
    await setup_entry(config_entry)

    assert er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{HEX_A}_support") is None


async def test_malformed_support_is_ignored(
    hass: HomeAssistant, fake_hub: FakeHub, config_entry: MockConfigEntry, setup_entry: SetupFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A) | {"support": 3, "support_gaps": "x"}
    await setup_entry(config_entry)

    device = config_entry.runtime_data.devices[HEX_A]
    assert (device.support, device.support_gaps) == (None, [])
    assert er.async_get(hass).async_get_entity_id("sensor", DOMAIN, f"{HEX_A}_support") is None
