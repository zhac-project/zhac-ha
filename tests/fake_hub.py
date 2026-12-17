# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""A fake ZHAC hub: the WebSocket API of ws_bridge.cpp, for tests.

An aiohttp server at /ws that speaks the hub's frames: `{"id", "cmd", "args"}` in, `{"id", "ok", "data" | "err"}` out,
`{"event", "data"}` pushed. It serves auth, ping, status, net.status, device.list (bare array, or pages once a
`cursor` is sent), device.get, device.attr.set and zigbee.permit_join, with the hub's error texts. `calls` records the
commands that change something (device.attr.set, zigbee.permit_join), as (cmd, args).

Not modelled: the 5 s sign-in deadline and the three-client limit.
"""

import asyncio
import json
import time
from typing import Any

from aiohttp import WSMsgType, web

# Rows of device.list leave out what only device.get carries.
_DETAIL_KEYS = ("exposes", "attrs", "eps", "clusters")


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
        self.silent_cmds: set[str] = set()  # commands that get no reply (a request timeout)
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
            "mac": "aa:bb:cc:dd:ee:ff",
            "speed_mbps": 100,
            "duplex": "full",
            "hostname": "zhac-test",
        }
        self._clients: dict[web.WebSocketResponse, bool] = {}  # socket -> signed in
        self._runner: web.AppRunner | None = None
        self._started = time.monotonic()

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/ws", self._handle_ws)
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

    async def drop_clients(self) -> None:
        """Close every socket from the hub's side."""
        await asyncio.gather(*(ws.close() for ws in list(self._clients)))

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
                if frame.get("cmd") not in self.silent_cmds:
                    await ws.send_json({"id": frame.get("id", 0), "ok": "err" not in reply, **reply})
        finally:
            self._clients.pop(ws, None)
        return ws

    def _dispatch(self, ws: web.WebSocketResponse, cmd: str | None, args: dict[str, Any]) -> dict[str, Any]:
        """The reply fields after "id" and "ok": {"data": ...}, {"err": ...}, or {} for a bare ok."""
        if not self._clients[ws]:
            if cmd == "auth" and args.get("token") == self.token:
                self._clients[ws] = True
                return {}
            return {"err": "auth failed" if cmd == "auth" else "auth required"}
        if cmd == "auth":
            return {}
        if cmd == "ping":
            return {"pong": True, "uptime_s": int(time.monotonic() - self._started)}
        if cmd == "status":
            return {"data": self.status_data}
        if cmd == "net.status":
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
        return {"err": "unknown cmd"}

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
            ({k: v for k, v in d.items() if k not in _DETAIL_KEYS} for d in self.devices.values()),
            key=lambda row: _ieee_int(row["ieee"]),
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
