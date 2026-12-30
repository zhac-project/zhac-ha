<!--
SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
SPDX-License-Identifier: Apache-2.0
-->

# Changelog

All notable changes to `zhac-ha` are recorded here. Format follows the convention used across the other ZHAC repos:
an `## [Unreleased]` section accumulates work, and its contents become the release-tag annotation.

## [Unreleased]

### Added

- **A Home Assistant integration for the ZHAC hub** (domain `zhac`, version 0.1.0, Home Assistant 2026.10 or newer).
  It talks to the hub over the hub's WebSocket API, with no MQTT broker; the connection is push-based, so a change
  on the hub shows in Home Assistant at once.
  - **Setup:** by host and port (`192.168.1.x` or `zhac.local`), or by discovery (zeroconf, `_http._tcp` names
    starting with `zhac`). The API token is needed only when the hub has sign-in on; the manual form always shows the
    optional field. The hub is recognised by its hardware address, so a new IP address updates the entry instead of
    adding a second one (for a hub with sign-in on, discovery asks for the token first). Several hubs can be set up
    side by side; the hub's own devices (Alarm, Hub Sound, Hub I/O) show up once for each hub. **Reauth:** a token
    the hub no longer accepts (for example after the admin password changed) opens a sign-in card for the new one;
    it refuses an address that now belongs to another hub.
  - **Entities (12 platforms):** `binary_sensor`, `climate`, `cover`, `event`, `fan`, `light`, `lock`, `number`,
    `select`, `sensor`, `switch`, `text`. They are built from what each device exposes, with the same choices as the
    hub's MQTT discovery (thermostat, light, cover, lock and fan are composed from several exposes; one light per
    channel). A device the hub reports as offline is unavailable. The state of a switch, light or cover follows the
    hub's report, never the command that was sent.
  - **PIN codes stay out:** the codes of keypads and locks (`action_code`, `pin_code` and the like) make no entity,
    since Home Assistant would keep them in its history. The press itself (arm, disarm, unlock) still arrives.
  - **Device triggers:** "Action" with the press as its subtype, for a device that reports presses (a remote, a
    button). Every press is also fired on the event bus as `zhac_action`.
  - **Service `zhac.permit_join`:** opens the Zigbee network for `duration` seconds (0 to 254, default 254; 0 closes
    it), on every hub or on the one `config_entry_id` names. Hubs that are away do not keep the others closed.
  - **Diagnostics:** the hub and its devices as the integration sees them. The host, the token, the hub's hardware
    address, IP addresses, every device address (also inside names) and the PINs of keypads and locks are redacted.
  - **Support sensor:** a diagnostic sensor "Support" for each device whose hub reports a support level, disabled by
    default (an older hub has none). Its state is that level, and its attribute `gaps` lists what the hub misses. The diagnostics download
    includes both, as of the last time the integration read the device.
  - **Reconnect:** the connection is pinged every 30 seconds. After a drop the entities turn unavailable, and the
    integration retries after 1 second, doubling up to once a minute, then reads the hub again so that devices added
    or removed meanwhile match. A hub that refuses the token is tried once more after 65 seconds (a lockout of Home
    Assistant's address is over by then), then the reauth flow starts. If another ZHAC hub answers at the entry's
    address (two hubs that swapped addresses), its snapshot is refused: no device is changed or removed, and the
    retries go on until the right hub is back.
  - Devices removed on the hub are removed from Home Assistant, also those removed while Home Assistant was not
    running. A device the hub no longer has can also be deleted by hand.
  - **Limits:** the link to the hub is plain `ws://`, so the token crosses the LAN in clear text: keep the hub on a
    trusted LAN and never forward its port. The hub serves at most 3 WebSocket clients at once (each open hub web
    page counts). No device timers, Zigbee groups or firmware updates yet; no light transitions or cover tilt buttons
    yet. The hub's MQTT discovery still works side by side, but with both on, every device shows twice.
  - **API version:** the integration reads the hub's API version at sign-in. A hub on API 1.x, or one from before the
    API version (v2026121601 and older), is supported. A hub on a newer major version is not set up: a repair issue
    asks to update the integration, and setup is not retried. A hub that comes back from an update on such a version
    shows the same issue; removing the entry clears it. A version the integration cannot read is treated as an older
    hub and logged once.
- **Set up with the hub's button**: with sign-in on, the setup card offers "Press the button on the hub" besides
  entering the token (also for discovery and for a new token after the password changed). The hub hands the token over
  once, after its BOOT button is held for 3 to 10 seconds within a minute; a hub without a usable button (the P4
  boards, or a firmware from before this) goes straight to the token field. The card reads the hub's public status
  first, so choosing costs no refused sign-in toward the hub's lockout. If another device is already waiting for the
  hub's button the card says so ("Don't press it"), and a lockout or a refused address have their own texts. Needs a
  hub firmware with link-button pairing; not tested on hardware yet.
- **An Identify button on the hub device** (Home Assistant's identify button class, in the hub's configuration entities):
  pressing it makes the hub beep and blink its status LED for a few seconds, so you can find it. It shows only when the
  hub offers it (a board with a speaker or an LED), and is unavailable while the hub is away. A hub that cannot (a muted
  speaker and no LED) answers with its reason, which Home Assistant shows. Needs a hub firmware with the identify
  command; not tested on hardware yet.
- **CI** (GitHub Actions, on push and pull request): hassfest, HACS validation (category integration) and the test
  suite with `ruff check`.
