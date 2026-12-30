<!--
SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
SPDX-License-Identifier: Apache-2.0
-->

# ZHAC for Home Assistant

A Home Assistant integration for the [ZHAC](https://zhac.org) Zigbee hub. It talks to the hub directly, over the
hub's own WebSocket connection: no MQTT broker, no YAML. Every paired Zigbee device shows up in Home Assistant as a
device with its entities, and changes appear at once, without polling.

Needs Home Assistant 2026.10 or newer, and a ZHAC hub that your Home Assistant can reach on the local network.

## Install

With [HACS](https://hacs.xyz):

1. In HACS, open the three-dot menu and choose **Custom repositories**.
2. Add `https://github.com/zhac-project/zhac-ha` with the category **Integration**.
3. Find **ZHAC** in HACS, download it and restart Home Assistant.

## Set up

Open **Settings → Devices & services**.

- **The hub is found on its own.** Home Assistant lists it as a discovered **ZHAC** hub. Choose **Add**. If sign-in
  is on in the hub, it asks for the API token (see below).
- **Or add it by hand.** Choose **Add integration**, pick **ZHAC** and fill in:
  - **Host**: the hub's IP address (recommended, for example `192.168.1.x`) or `zhac.local`. Use the IP address if
    the name doesn't work. A hub with sign-in turned off refuses other host names, so do not use a DNS name from your
    router or a proxy.
  - **Port**: 80.
  - **Sign-in token**: the API token, only when sign-in is on in the hub. Leave it empty otherwise.

### Where to find the API token

In the hub's web UI, open **Settings** and find the card **Misc**:

1. Look at the switch **Auth (bearer token)**. If it is off, the hub needs no token and there is nothing to find.
2. If it is on, the row **API token:** is shown below the switches. Press **Show** to read the token, or **Copy** to
   copy it.

The token is not the admin password. Changing the admin password (card **Admin password**, same page) also changes
the token. About a minute later Home Assistant asks you to sign in again: enter the new token when it does.

A hub is recognised by its hardware address, not by its IP address: when it comes up under a new address, discovery
updates the existing entry instead of adding the hub a second time. For a hub with sign-in on, discovery first asks for
the API token, then updates the entry. Several hubs can be added side by side, each as its own entry.

## What you get

One Home Assistant device for the hub, and one for each Zigbee device; the hub's own devices (Alarm, Hub Sound,
Hub I/O) appear too. A device that the hub reports as offline shows as unavailable, and so does everything while the
hub itself is out of reach. Home Assistant reconnects on its own, first after 1 second, then after 2, 4 and so on up to
once a minute, and reads the devices again when the hub is back. Removing a device on the hub removes it from Home
Assistant, also when that happened while Home Assistant was not running. A device the hub no longer has can also be
deleted on its device page.

What a device becomes follows what it can do:

| Platform | Used for |
|---|---|
| `sensor` | Measurements and read-only values: temperature, humidity, power, energy, battery, illuminance and the like |
| `binary_sensor` | Contact, occupancy, presence, water leak, smoke, gas, tamper, low battery and other on/off readings |
| `switch` | Plugs, relays and other on/off settings |
| `light` | On/off, brightness, colour temperature and colour; a device with several channels gets one light per channel |
| `climate` | Thermostats and radiator valves: target and current temperature, mode, preset, fan mode |
| `cover` | Blinds, curtains and shutters: open, close, stop, position |
| `lock` | Locks |
| `fan` | Fans: on/off and preset modes |
| `number` | Adjustable values, such as a setpoint offset or a delay |
| `select` | Choices from a list, such as an operating mode |
| `text` | Free text settings |
| `event` | Button and remote presses |
| `button` | The hub's own Identify button (the hub beeps and blinks its LED, so you can find it), when the hub offers it |

### Button and remote presses

A device that reports presses gets an **event** entity. In an automation, choose the device as the trigger and pick
**Action** with the press you want (for example one named after the button). The same presses are on the event bus
as `zhac_action`, with `device_id`, `ieee`, `key` and `action` in the event data.

### PIN codes

The PIN codes of keypads and locks are not shown in Home Assistant, because it would keep them in its history. Arming,
disarming and unlocking still arrive as presses, without the code. Codes can't be set from Home Assistant either.

### Service `zhac.permit_join`

Opens the Zigbee network so that new devices can join.

| Field | Meaning |
|---|---|
| `duration` | Seconds the network stays open, 0 to 254 (default 254). 0 closes it. |
| `config_entry_id` | Optional. The hub to open. Every hub when empty. |

```yaml
action: zhac.permit_join
data:
  duration: 120
```

### Diagnostics

On the integration page, choose **Download diagnostics** to attach it to a bug report. The host, the token, the hub's
hardware address, the IP address, every device address and the PINs of keypads and locks are replaced with
`**REDACTED**`.

## Limits

- The integration talks to the hub over plain `ws://`, so the token crosses the LAN in clear text. Keep the hub on a
  trusted LAN and never forward its port.
- The hub serves at most 3 WebSocket connections at once. Home Assistant uses one, and every open hub web page uses
  one more, so keep few hub tabs open. When all 3 are taken, Home Assistant cannot connect until one closes.
- Device timers, Zigbee groups and firmware updates are not in Home Assistant yet. Use the hub's web UI for them.
- Light transitions and the open-tilt and close-tilt buttons of a cover are not offered yet.

### Together with MQTT discovery

The hub can also show its devices in Home Assistant through the MQTT integration (hub web UI, **Settings → MQTT**,
switch **Home Assistant discovery**). That still works side by side with this integration, but with both on, every
device appears twice. Pick one:

- **This integration only:** turn **Home Assistant discovery** off in the hub. The MQTT copies disappear; the hub's
  MQTT client can stay on for other uses.
- **MQTT only:** remove the ZHAC entry in **Settings → Devices & services**.

Automations and dashboards that use the entities of one way must be pointed at the other's when you switch.

## Development

```sh
python3.14 -m venv .venv && .venv/bin/pip install -r requirements-test.txt ruff
.venv/bin/pytest -q && .venv/bin/ruff check .
```

## Licence

Apache-2.0, see [LICENSE](LICENSE).
