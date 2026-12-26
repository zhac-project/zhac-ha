# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The hub's state in Home Assistant: its devices, kept current by its pushes, and the link that carries them.

One `ZhacHub` per config entry. `async_start` connects and takes a snapshot (`net.status`, `status`, `device.list` by
cursor, `device.get` per device); the pushes (`attr.changed`, `attr.bulk`, `device.added`, `device.removed`) then keep
`devices` current. A supervisor task pings every KEEPALIVE_S and, when the hub drops the socket or stops answering,
reconnects with back-off and takes a fresh snapshot, telling the listeners what changed. The same client object is
reused: its listeners survive `connect()`. A snapshot from a hub with another MAC than the entry's is refused like an
unreachable hub (another hub took over the address): the devices stay as they are, and the retries go on. A refused
token is tried once more, AUTH_RETRY_S later, never again (the hub locks a peer out after a few). A hub that comes
back on an API major this integration does not know is not retried: the listeners are told, and it stays away.

Everything here runs on the event loop; listeners are plain callbacks, called synchronously.
"""

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from homeassistant.helpers.device_registry import format_mac

from .api import AuthFailed, HubClient, HubCommandError, HubError, UnsupportedApi
from .const import AUTH_RETRY_S, KEEPALIVE_S, RECONNECT_MAX_S, RECONNECT_MIN_S, REQUEST_TIMEOUT_S
from .mapping import SUPPORT_SPEC, EntitySpec, build_entities

_LOGGER = logging.getLogger(__name__)


@dataclass
class ZhacDevice:
    ieee: str  # "0x…" as the hub sends it
    ieee_hex: str  # 16 lower-case hex
    name: str
    vendor: str | None
    model: str | None
    local: bool  # the hub's own devices (Hub I/O, Alarm, Hub Sound)
    offline: bool
    attrs: dict[str, Any]
    exposes: list[dict[str, Any]] = field(default_factory=list)  # as the hub last sent them
    specs: list[EntitySpec] = field(default_factory=list)
    support: str | None = None  # device.get "support"; None from an older hub or for a local device
    support_gaps: list[dict[str, Any]] = field(default_factory=list)  # device.get "support_gaps", as sent


@dataclass(frozen=True)
class HubInfo:
    mac: str  # format_mac'd: the config entry's unique id
    fw: str | None
    sku: str | None
    target: str | None
    hostname: str | None
    host: str
    identify: bool = False  # status "identify": the board has a speaker or an LED, so hub.identify can find it


def _ieee_hex(ieee: Any) -> str | None:
    """16 lower-case hex digits of an IEEE as the hub writes it ("0x00124B0001000001"); None for anything else."""
    try:
        value = int(ieee, 16)
    except (TypeError, ValueError):
        return None
    return f"{value:016x}" if 0 < value < 1 << 64 else None


def _event_keys(device: ZhacDevice) -> set[str]:
    return {key for spec in device.specs if spec.platform == "event" for key in spec.keys.values()}


class ZhacHub:
    def __init__(self, client_factory: Callable[[], HubClient], expected_mac: str | None = None) -> None:
        self._client_factory = client_factory
        self._expected_mac = expected_mac  # the entry's unique id: only this hub is read; None: any
        self._client: HubClient | None = None
        self._task: asyncio.Task[None] | None = None  # the supervisor: keepalive, then reconnect
        self._adding: dict[str, asyncio.Task[None]] = {}  # device.added pushes whose device.get is in flight
        self._remove_push_listener: Callable[[], None] = lambda: None
        self._lost = asyncio.Event()  # the hub dropped the socket
        self._buffer: list[tuple[str, Any]] | None = None  # pushes that arrive while a snapshot is read
        self._device_listeners: list[Callable[[str, str], None]] = []
        self._state_listeners: dict[str, list[Callable[[], None]]] = {}
        self._availability_listeners: list[Callable[[], None]] = []
        self._action_listeners: list[Callable[[str, str, str], None]] = []
        self._auth_failed_listeners: list[Callable[[], None]] = []
        self._unsupported_api_listeners: list[Callable[[str], None]] = []
        self.info: HubInfo | None = None
        self.devices: dict[str, ZhacDevice] = {}  # by ieee_hex
        self.connected = False

    async def async_start(self) -> None:
        """Connect and take the first snapshot. Raises AuthFailed (wrong token) or HubError (unreachable)."""
        client = self._client = self._client_factory()
        self._remove_push_listener = client.add_push_listener(self._on_push)
        client.add_close_listener(self._lost.set)
        try:
            await client.connect()
            await self._sync(client)
        except BaseException:
            await client.close()
            raise
        self._set_connected(True)
        self._task = asyncio.create_task(self._supervise(client), name=f"zhac hub {client.host}")

    async def async_stop(self) -> None:
        """Stop the supervisor and close the socket. The listeners are not told.

        The push listener goes first, so no frame that is still in flight starts a listener call or a device.get.
        """
        self._remove_push_listener()
        tasks = [task for task in (self._task, *self._adding.values()) if task]
        self._task = None
        self._adding.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._client:
            await self._client.close()
        self.connected = False

    def identity(self, device: ZhacDevice) -> str:
        """A device's id in Home Assistant: its device identifier, and its entities' unique ids start with it.

        A Zigbee device's is its IEEE, so one moved to another hub stays the same device. The hub's own devices (Alarm,
        Hub Sound, Hub I/O) have the same IEEE on every hub: theirs is scoped by the hub's MAC.
        """
        assert self.info is not None  # async_start read it
        return f"{self.info.mac}_{device.ieee_hex}" if device.local else device.ieee_hex

    def add_device_listener(self, cb: Callable[[str, str], None]) -> Callable[[], None]:
        """Call cb("added" | "removed" | "updated", ieee_hex) when a device appears, goes, or is read again."""
        return self._subscribe(self._device_listeners, cb)

    def add_state_listener(self, ieee_hex: str, cb: Callable[[], None]) -> Callable[[], None]:
        """Call cb() when the attrs or the offline flag of one device may have changed."""
        return self._subscribe(self._state_listeners.setdefault(ieee_hex, []), cb)

    def add_availability_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        """Call cb() when `connected` changes."""
        return self._subscribe(self._availability_listeners, cb)

    def add_action_listener(self, cb: Callable[[str, str, str], None]) -> Callable[[], None]:
        """Call cb(ieee_hex, key, value) for each press a device reports through an event entity's key."""
        return self._subscribe(self._action_listeners, cb)

    def add_auth_failed_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        """Call cb() when a reconnect is refused for its token, also on the one more try. The hub then stays away."""
        return self._subscribe(self._auth_failed_listeners, cb)

    def add_unsupported_api_listener(self, cb: Callable[[str], None]) -> Callable[[], None]:
        """Call cb(version) when a reconnect finds an API major this integration does not support.

        The hub then stays away.
        """
        return self._subscribe(self._unsupported_api_listeners, cb)

    async def async_set(self, ieee_hex: str, values: dict[str, Any]) -> bool:
        """Set attrs. True: the hub applied it. False: the hub queued the write; the state follows once it is done.

        Raises HubCommandError when the hub refuses, HubError when it cannot be reached.
        """
        device = self.devices.get(ieee_hex)
        if device is None:
            raise HubCommandError("device not found")
        reply = await self._request("device.attr.set", {"ieee": device.ieee, "values": values})
        return reply.get("status") != "queued"

    async def async_permit_join(self, duration: int) -> None:
        """Open the network for `duration` seconds (0..254, the hub checks; 0 closes it)."""
        await self._request("zigbee.permit_join", {"duration": duration})

    async def async_identify(self) -> None:
        """Make the hub beep and blink its LED, so it can be found. Raises HubCommandError when the hub refuses (muted,
        no speaker or LED), HubError when it cannot be reached."""
        await self._request("hub.identify")

    # --- link: keepalive, reconnect -----------------------------------------------------------------------

    async def _supervise(self, client: HubClient) -> None:
        while True:
            await self._keepalive(client)
            _LOGGER.warning("lost the ZHAC hub at %s, reconnecting", client.host)
            self._set_connected(False)
            if not await self._reconnect(client):
                return

    async def _keepalive(self, client: HubClient) -> None:
        """Ping every KEEPALIVE_S; return when the hub dropped the socket or a ping went unanswered."""
        while True:
            try:
                await asyncio.wait_for(self._lost.wait(), KEEPALIVE_S)
                return
            except TimeoutError:
                pass
            try:
                await client.request("ping", timeout=REQUEST_TIMEOUT_S)
            except HubError as err:
                _LOGGER.debug("ping failed: %s", err)
                await client.close()  # closing it ourselves tells no close listener
                return

    async def _reconnect(self, client: HubClient) -> bool:
        """Retry with back-off until the hub is back and read again (True), or it refuses the token twice (False).

        False also when the hub comes back on an API major that is not supported: there is nothing to retry.

        A refused token is tried once more after AUTH_RETRY_S: a lockout of this address (others' failures from it)
        is over by then, a wrong token is not. Two tries that far apart never cause a lockout themselves.
        """
        delay = RECONNECT_MIN_S
        refused = False
        while True:
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_S)
            self._lost.clear()
            try:
                await client.connect()
                await self._sync(client)
            except AuthFailed:
                if not refused:
                    refused, delay = True, AUTH_RETRY_S
                    _LOGGER.warning("the ZHAC hub at %s refused the token, trying once more", client.host)
                    continue
                _LOGGER.error("the ZHAC hub at %s refused the token", client.host)
                self._notify(self._auth_failed_listeners)
                return False
            except UnsupportedApi as err:  # an update of the hub: only an update of the integration helps
                _LOGGER.error(
                    "the ZHAC hub at %s now uses API %s: update the ZHAC integration", client.host, err.version
                )
                self._notify(self._unsupported_api_listeners, err.version)
                return False
            except Exception as err:  # the supervisor must outlive whatever a reply can do
                link = isinstance(err, HubError)  # anything else is a bug: keep its traceback
                _LOGGER.log(logging.DEBUG if link else logging.WARNING, "reconnect failed: %r", err, exc_info=not link)
                await client.close()
                continue
            _LOGGER.info("the ZHAC hub at %s is back", client.host)
            self._set_connected(True)
            return True

    def _set_connected(self, connected: bool) -> None:
        if connected != self.connected:
            self.connected = connected
            self._notify(self._availability_listeners)

    async def _request(self, cmd: str, args: dict[str, Any] | None = None, timeout: float = REQUEST_TIMEOUT_S) -> Any:
        if self._client is None:
            raise HubError("not started")
        return await self._client.request(cmd, args, timeout)

    # --- snapshot ------------------------------------------------------------------------------------------

    async def _sync(self, client: HubClient) -> None:
        """Read the hub, make `devices` match it and tell the listeners; then replay the pushes read meanwhile."""
        self._buffer = []
        try:
            info, rows = await self._read_hub(client)
        finally:
            buffered, self._buffer = self._buffer, None
        if self._expected_mac and info.mac != self._expected_mac:  # another hub at this address: touch nothing
            raise HubError(f"the hub at {client.host} is {info.mac}, not {self._expected_mac}")
        # No await from here on: nothing slips between the snapshot and the pushes after it.
        gone = [ieee_hex for ieee_hex in self.devices if ieee_hex not in rows]
        added = [ieee_hex for ieee_hex in rows if ieee_hex not in self.devices]
        kept = [ieee_hex for ieee_hex in rows if ieee_hex in self.devices]
        for ieee_hex in gone:
            del self.devices[ieee_hex]
        for ieee_hex, row in rows.items():
            self._store(ieee_hex, row)
        self.info = info
        for kind, ieee_hex in [("removed", h) for h in gone] + [("added", h) for h in added]:
            self._notify(self._device_listeners, kind, ieee_hex)
        for ieee_hex in kept:
            self._notify(self._device_listeners, "updated", ieee_hex)
            self._notify_state(ieee_hex)
        for event, data in buffered:
            self._handle(event, data)

    @staticmethod
    async def _read_hub(client: HubClient) -> tuple[HubInfo, dict[str, dict[str, Any]]]:
        try:
            net = await client.request("net.status")  # the MAC: the hub's identity, no snapshot without it
            try:
                status = await client.request("status.get")
            except HubCommandError as err:  # firmware, SKU and target are only shown: unknown is fine
                _LOGGER.debug("status: %s", err)
                status = {}
            info = HubInfo(
                mac=format_mac(net["mac"]),
                fw=status.get("fw"),
                sku=status.get("sku"),
                target=status.get("target"),
                hostname=net.get("hostname"),
                host=client.host,
                identify=status.get("identify") is True,
            )
            listed: list[str] = []
            cursor = "0x0"
            while True:
                page = await client.request("device.list", {"cursor": cursor})
                listed += [item["ieee"] for item in page["items"]]
                if not (next_cursor := page.get("next_cursor")):
                    break
                if next_cursor == cursor:
                    raise HubError("device.list: the cursor did not advance")
                cursor = next_cursor
            rows: dict[str, dict[str, Any]] = {}
            for ieee in listed:
                if (ieee_hex := _ieee_hex(ieee)) is None:
                    continue
                try:
                    rows[ieee_hex] = await client.request("device.get", {"ieee": ieee})
                except HubCommandError as err:
                    if str(err) != "device not found":  # gone since the list; any other refusal fails the snapshot
                        raise
            return info, rows
        except (KeyError, TypeError, AttributeError) as err:
            raise HubError(f"unexpected reply: {err!r}") from err

    def _store(self, ieee_hex: str, row: dict[str, Any]) -> None:
        """Make `devices[ieee_hex]` match a device.get row: the known object is updated in place.

        A row without an `exposes` list (the hub leaves the key out when it is short of memory) keeps the specs read
        before, so the device's entities stay, with their names and areas; an empty list is the hub's word.
        """
        ieee = row.get("ieee") or f"0x{ieee_hex.upper()}"  # the hub's own format, should a row lack it
        attrs = row.get("attrs") if isinstance(row.get("attrs"), dict) else {}
        support = row.get("support") if isinstance(row.get("support"), str) else None
        fields: dict[str, Any] = {
            "ieee": ieee,
            "name": str(row.get("name") or row.get("friendly") or ieee),
            "vendor": row.get("vendor") or None,
            "model": row.get("model") or None,
            "local": bool(row.get("local")),
            "offline": bool(row.get("offline")),
            "attrs": dict(attrs),
            "support": support,
            "support_gaps": gaps if isinstance(gaps := row.get("support_gaps"), list) else [],
        }
        if isinstance(exposes := row.get("exposes"), list):
            specs = build_entities(exposes) + ([SUPPORT_SPEC] if support is not None else [])
            fields |= {"exposes": exposes, "specs": specs}
        if (device := self.devices.get(ieee_hex)) is None:
            self.devices[ieee_hex] = ZhacDevice(ieee_hex=ieee_hex, **fields)
        else:
            for name, value in fields.items():
                setattr(device, name, value)

    # --- pushes --------------------------------------------------------------------------------------------

    def _on_push(self, event: str, data: Any) -> None:
        if self._buffer is not None:
            self._buffer.append((event, data))
        else:
            self._handle(event, data)

    def _handle(self, event: str, data: Any) -> None:
        if event == "attr.changed":
            self._attr_changed(data)
        elif event == "attr.bulk":
            self._attr_bulk(data)
        elif event == "device.added":
            self._device_added(data)
        elif event == "device.removed":
            self._device_removed(data)

    def _device_of(self, data: Any) -> ZhacDevice | None:
        """The known device a push is about; None for an unknown IEEE or a payload that is not an object."""
        if not isinstance(data, dict) or (ieee_hex := _ieee_hex(data.get("ieee"))) is None:
            return None
        return self.devices.get(ieee_hex)

    def _attr_changed(self, data: Any) -> None:
        device = self._device_of(data)
        if device is None or "value" not in data or not isinstance(key := data.get("key"), str):
            return
        value = data["value"]
        device.attrs[key] = value
        self._notify_state(device.ieee_hex)
        # An empty value is the press being over, not a press.
        if isinstance(value, str) and value and key in _event_keys(device):
            self._notify(self._action_listeners, device.ieee_hex, key, value)

    def _attr_bulk(self, data: Any) -> None:
        for entry in data if isinstance(data, list) else ():
            if (device := self._device_of(entry)) is None:
                continue
            if isinstance(entry.get("attrs"), dict):
                device.attrs.update(entry["attrs"])
            if "offline" in entry:
                device.offline = bool(entry["offline"])
            self._notify_state(device.ieee_hex)

    def _device_added(self, data: Any) -> None:
        if not isinstance(data, dict) or (ieee_hex := _ieee_hex(data.get("ieee"))) is None or ieee_hex in self._adding:
            return
        self._adding[ieee_hex] = asyncio.create_task(self._fetch(ieee_hex, data["ieee"]))

    async def _fetch(self, ieee_hex: str, ieee: str) -> None:
        try:
            row = await self._request("device.get", {"ieee": ieee})
        except HubError as err:  # it left again, or the socket dropped: the next snapshot has the truth
            _LOGGER.debug("device.get %s after device.added: %s", ieee, err)
            return
        finally:
            if self._adding.get(ieee_hex) is asyncio.current_task():  # not a newer add for the same device
                del self._adding[ieee_hex]
        known = ieee_hex in self.devices
        self._store(ieee_hex, row)
        self._notify(self._device_listeners, "updated" if known else "added", ieee_hex)
        if known:
            self._notify_state(ieee_hex)

    def _device_removed(self, data: Any) -> None:
        ieee_hex = _ieee_hex(data.get("ieee")) if isinstance(data, dict) else None
        if ieee_hex is None:
            return
        if task := self._adding.pop(ieee_hex, None):
            task.cancel()  # the device.get in flight must not bring it back
        if self.devices.pop(ieee_hex, None):
            self._notify(self._device_listeners, "removed", ieee_hex)

    # --- listeners -----------------------------------------------------------------------------------------

    @staticmethod
    def _subscribe[T](listeners: list[T], cb: T) -> Callable[[], None]:
        listeners.append(cb)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                listeners.remove(cb)

        return remove

    def _notify_state(self, ieee_hex: str) -> None:
        self._notify(self._state_listeners.get(ieee_hex, []))

    @staticmethod
    def _notify(listeners: list[Any], *args: Any) -> None:
        for cb in list(listeners):
            try:
                cb(*args)
            except Exception:
                _LOGGER.exception("listener %r failed", cb)
