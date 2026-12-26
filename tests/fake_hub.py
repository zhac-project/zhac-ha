# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""A fake ZHAC hub: the WebSocket API of ws_bridge.cpp, for tests.

An aiohttp server at /ws that speaks the hub's frames: `{"id", "cmd", "args"}` in, `{"id", "ok", "data" | "err"}` out,
`{"event", "data"}` pushed. It serves auth, ping, status, net.status, device.list (bare array, or pages once a
`cursor` is sent), device.get, device.attr.set, zigbee.permit_join and hub.identify, with the hub's error texts. `calls`
records the commands that change something (device.attr.set, zigbee.permit_join, hub.identify), as (cmd, args). `silent_cmds` get no reply at
all; `error_cmds` are refused; `hold_cmds` are answered only when the test calls `release_held`, in any order.
A successful auth answers `{"data": {"api_version": <api_version>}}`; with `api_version` None, a bare ok, as a hub from
before the API contract does.

The hub's two public REST routes for pairing with its button (auth.cpp) are served too: `POST /api/auth/pair` and
`GET /api/auth/pair/<request_id>`. `pair_button` False answers 501 `no_button`, `pair_busy` 409 `pair_busy`, and a hub
with sign-in off (`token` None) `{"ok": true, "auth": false}`. Each poll answers the next status of `pair_script`
("pending", "approved", "expired"; the last one repeats); "approved" carries `pair_token` (default: the hub's token)
once, after which the id is unknown (404). `pair_calls` records ("POST", body) and ("GET", request_id).
`pair_refusal` (status, error) makes the POST answer that instead (429 too_many_attempts, 403 cross_site);
`pair_poll_refusal` does the same for every poll after the first; `pair_routes` False is a firmware from before
the pairing routes (405 on the POST, 404 on a poll, no `pair_button` in the status). The public `GET /api/status`
tells what the sign-in page needs: `auth_enabled` and `pair_button`; `status_reads` counts it.

Not modelled: the 5 s sign-in deadline and the three-client limit.
"""

import asyncio
import json
import time
from collections.abc import Callable, Sequence
from typing import Any

from aiohttp import WSMsgType, web

HUB_MAC = "aa:bb:cc:dd:ee:ff"
OTHER_MAC = "11:22:33:44:55:66"  # a second hub's
# The hub's own devices have fixed IEEEs, the same on every hub (zhac-wired-core alarm.h, user_io.h).
ALARM_IEEE = "0x025A484143414C00"
HUB_IO_IEEE = "0x025A484143494F00"


async def until(condition: Callable[[], object]) -> None:
    """Wait (at most 2 s) until condition() is true."""
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.005)


def device_row(
    ieee: str,
    name: str = "Lamp",
    *,
    vendor: str = "IKEA",
    model: str = "LED1545G12",
    exposes: list[dict[str, Any]] | None = None,
    attrs: dict[str, Any] | None = None,
    offline: bool = False,
    local: bool = False,
) -> dict[str, Any]:
    """A device.get-shaped row, as cmd_device_get builds it.

    The hub sends `offline` and `local` only when true, so a False here leaves the key out.
    """
    row: dict[str, Any] = {
        "ieee": ieee,
        "nwk": 0x1234,
        "friendly": name,
        "name": name,
        "model": model,
        "vendor": vendor,
        "manufacturer": vendor,
        "model_id": model,
        "mfr": 4476,
        "power_source": 1,
        "type": 1,
        "last_seen": 0,
        "lqi": 120,
        "bat_pct": 0,
        "ep_count": 1,
        "eps": [1],
        "clusters": [[0, 6]],
        "attrs": {"state": True} if attrs is None else attrs,
        "exposes": [{"name": "state", "type": "binary", "access": 7}] if exposes is None else exposes,
    }
    if offline:
        row["offline"] = True
    if local:
        row["local"] = True
    return row


def _list_row(device: dict[str, Any], paged: bool) -> dict[str, Any]:
    """A device.list row (devlist_row): a summary. The bare-array list adds `offline` and `local` when true."""
    row = {
        **{k: device[k] for k in ("ieee", "nwk", "friendly", "name", "model", "manufacturer", "vendor", "model_id")},
        "known": True,
        "last_seen": device["last_seen"],
        "lqi": device["lqi"],
        "battery": device["bat_pct"],
        "ep_count": device["ep_count"],
    }
    if not paged:
        row.update({k: True for k in ("offline", "local") if device.get(k)})
    return row


def _ieee_int(ieee: Any) -> int:
    """The IEEE as a number; 0 for anything the hub's parse_ieee refuses."""
    try:
        return int(ieee, 16)
    except (TypeError, ValueError):
        return 0


class FakeHub:
    host = "127.0.0.1"

    def __init__(self, port: int, token: str | None = None, page_size: int = 100) -> None:
        self.port = port
        self.token = token  # None: sign-in off
        self.page_size = page_size
        self.devices: dict[str, dict[str, Any]] = {}  # ieee -> a device.get-shaped dict
        self.queued_ieee: set[str] = set()  # device.attr.set answers {"status": "queued"} for these
        self.calls: list[tuple[str, dict[str, Any]]] = []
        # The auth reply's data.api_version; None: a bare ok, as a hub from before the contract answers.
        self.api_version: Any = "1.0"
        self.pings = 0  # pings answered or not
        self.net_status_reads = 0  # net.status asked once signed in
        self.refused_sign_ins: list[float] = []  # time.monotonic() of each auth refused for its token
        self.pair_button = True  # the board has the pairing button; False: 501 no_button
        self.pair_busy = False  # a request is already open: 409 pair_busy
        self.pair_refusal: tuple[int, str] | None = None  # the POST is refused with this status and error
        self.pair_poll_refusal: tuple[int, str] | None = None  # every poll after the first is
        self.pair_routes = True  # False: a firmware from before the pairing routes
        self.status_reads = 0  # the public GET /api/status
        self.pair_script: list[str] = ["approved"]  # the status each poll answers, in order; the last one repeats
        self.pair_token: str | None = None  # what "approved" hands out; None: the hub's own token
        self.pair_calls: list[tuple[str, Any]] = []  # ("POST", body) and ("GET", request_id)
        self.pair_request_id = "0123456789abcdef0123456789abcdef"
        self._pair_polls = 0
        self._pair_taken = False
        self.silent_cmds: set[str] = set()  # commands that get no reply (a request timeout)
        self.error_cmds: dict[str, str] = {}  # command -> the err text it is refused with (once signed in)
        self.hold_cmds: set[str] = set()  # commands whose reply waits in `held` until release_held
        self.held: list[tuple[web.WebSocketResponse, dict[str, Any]]] = []  # (socket, reply frame), in arrival order
        self.status_data: dict[str, Any] = {
            "fw": "v2026121601",
            "sku": "wired",
            "target": "esp32s31",
            "hostname": "zhac-test",
        }
        self.net_status_data: dict[str, Any] = {
            "transport": "ethernet",
            "link_up": True,
            "has_ip": True,
            "ip": self.host,
            "netmask": "255.255.255.0",
            "gateway": "192.168.1.1",
            "mac": HUB_MAC,
            "speed_mbps": 100,
            "duplex": "full",
            "hostname": "zhac-test",
        }
        self._clients: dict[web.WebSocketResponse, bool] = {}  # socket -> signed in
        self._runner: web.AppRunner | None = None
        self._started = time.monotonic()

    @property
    def client_count(self) -> int:
        """Sockets open now, signed in or not."""
        return len(self._clients)

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/ws", self._handle_ws)
        app.router.add_get("/api/status", self._rest_status)
        app.router.add_post("/api/auth/pair", self._pair_start)
        app.router.add_get("/api/auth/pair/{request_id}", self._pair_poll)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        await web.TCPSite(self._runner, self.host, self.port).start()

    async def stop(self) -> None:
        await self.drop_clients()
        if self._runner:
            await self._runner.cleanup()
            self._runner = None

    async def push(self, event: str, data: Any) -> None:
        """Broadcast `{"event", "data"}` to the signed-in sockets, as the hub does."""
        for ws, authed in list(self._clients.items()):
            if authed:
                await ws.send_json({"event": event, "data": data})

    async def wait_held(self, count: int) -> None:
        """Wait until `count` replies are held."""
        async with asyncio.timeout(2):
            while len(self.held) < count:
                await asyncio.sleep(0.005)

    async def release_held(self, order: Sequence[int] | None = None) -> None:
        """Send the held replies, in `order` (indexes into `held`; default: arrival order), and forget them."""
        held, self.held = self.held, []
        for index in range(len(held)) if order is None else order:
            ws, frame = held[index]
            await ws.send_json(frame)

    async def drop_clients(self) -> None:
        """Close every socket from the hub's side."""
        await asyncio.gather(*(ws.close() for ws in list(self._clients)))

    async def _rest_status(self, request: web.Request) -> web.Response:
        """What the hub answers without a token: the sign-in page's facts."""
        self.status_reads += 1
        body: dict[str, Any] = {"sku": "wired", "auth_enabled": self.token is not None, "auth_setup_required": False}
        if self.pair_routes:
            body["pair_button"] = self.pair_button
        return web.json_response(body)

    async def _pair_start(self, request: web.Request) -> web.Response:
        self.pair_calls.append(("POST", await request.json()))
        if not self.pair_routes:
            return web.Response(status=405, text="405: Method Not Allowed")
        if self.pair_refusal:
            return web.json_response({"error": self.pair_refusal[1]}, status=self.pair_refusal[0])
        if self.token is None:
            return web.json_response({"ok": True, "auth": False})
        if not self.pair_button:
            return web.json_response({"error": "no_button"}, status=501)
        if self.pair_busy:
            return web.json_response({"error": "pair_busy"}, status=409)
        self._pair_polls = 0
        self._pair_taken = False
        return web.json_response({"request_id": self.pair_request_id, "expires_in": 60})

    async def _pair_poll(self, request: web.Request) -> web.Response:
        request_id = request.match_info["request_id"]
        self.pair_calls.append(("GET", request_id))
        if not self.pair_routes:
            return web.Response(status=404, text="404: Not Found")
        if self.pair_poll_refusal and self._pair_polls:
            return web.json_response({"error": self.pair_poll_refusal[1]}, status=self.pair_poll_refusal[0])
        if request_id != self.pair_request_id or self._pair_taken:
            return web.json_response({"error": "unknown_request"}, status=404)
        status = self.pair_script[min(self._pair_polls, len(self.pair_script) - 1)]
        self._pair_polls += 1
        if status != "approved":
            return web.json_response({"status": status})
        self._pair_taken = True
        return web.json_response({"status": "approved", "token": self.pair_token or self.token or ""})

    async def _handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self._clients[ws] = self.token is None  # sign-in off: the socket starts signed in
        try:
            async for msg in ws:
                if msg.type is not WSMsgType.TEXT:
                    continue
                frame = json.loads(msg.data)
                reply = self._dispatch(ws, frame.get("cmd"), frame.get("args") or {})
                answer = {"id": frame.get("id", 0), "ok": "err" not in reply, **reply}
                if frame.get("cmd") in self.hold_cmds:
                    self.held.append((ws, answer))
                elif frame.get("cmd") not in self.silent_cmds:
                    await ws.send_json(answer)
        finally:
            self._clients.pop(ws, None)
        return ws

    def _dispatch(self, ws: web.WebSocketResponse, cmd: str | None, args: dict[str, Any]) -> dict[str, Any]:
        """The reply fields after "id" and "ok": {"data": ...}, {"err": ...}, or {} for a bare ok."""
        if not self._clients[ws]:
            if cmd == "auth" and args.get("token") == self.token:
                self._clients[ws] = True
                return self._auth_ok()
            if cmd == "auth":
                self.refused_sign_ins.append(time.monotonic())
            return {"err": "auth failed" if cmd == "auth" else "auth required"}
        if cmd == "auth":
            return self._auth_ok()
        if cmd in self.error_cmds:
            return {"err": self.error_cmds[cmd]}
        if cmd == "ping":
            self.pings += 1
            return {"pong": True, "uptime_s": int(time.monotonic() - self._started)}
        if cmd == "status.get":
            return {"data": self.status_data}
        if cmd == "net.status":
            self.net_status_reads += 1
            return {"data": self.net_status_data}
        if cmd == "device.list":
            return self._device_list(args.get("cursor"))
        if cmd == "device.get":
            device, err = self._find(args)
            return {"err": err} if err else {"data": device}
        if cmd == "device.attr.set":
            return self._attr_set(args)
        if cmd == "zigbee.permit_join":
            duration = args.get("duration", -1)
            if not isinstance(duration, int) or not 0 <= duration <= 254:
                return {"err": "duration 0-254"}
            self.calls.append((cmd, args))
            return {}
        if cmd == "hub.identify":
            self.calls.append((cmd, args))
            return {"data": {"sound": True, "led": False}}
        return {"err": "unknown cmd"}

    def _auth_ok(self) -> dict[str, Any]:
        return {} if self.api_version is None else {"data": {"api_version": self.api_version}}

    def _find(self, args: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        ieee = args.get("ieee")
        if ieee is None:
            return None, "missing ieee"
        if not _ieee_int(ieee):
            return None, "bad ieee"
        for device in self.devices.values():
            if _ieee_int(device["ieee"]) == _ieee_int(ieee):
                return device, None
        return None, "device not found"

    def _device_list(self, cursor: str | None) -> dict[str, Any]:
        rows = sorted(
            (_list_row(d, cursor is not None) for d in self.devices.values()), key=lambda row: _ieee_int(row["ieee"])
        )
        if cursor is None:
            return {"data": rows}
        rows = [row for row in rows if _ieee_int(row["ieee"]) > _ieee_int(cursor)]
        page, more = rows[: self.page_size], len(rows) > self.page_size
        return {"data": {"items": page, **({"next_cursor": page[-1]["ieee"]} if more else {})}}

    def _attr_set(self, args: dict[str, Any]) -> dict[str, Any]:
        if "ieee" not in args or ("key" not in args and not isinstance(args.get("values"), dict)):
            return {"err": "missing ieee or key"}
        device, err = self._find(args)
        if err:
            return {"err": err}
        self.calls.append(("device.attr.set", args))
        return {"data": {"status": "queued"}} if device["ieee"] in self.queued_ieee else {}
