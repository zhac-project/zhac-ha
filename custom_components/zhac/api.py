# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The hub's WebSocket API: one socket, requests matched to replies by id, pushes to listeners.

Frames (ws_bridge.cpp): `{"id": N, "cmd": "<verb>", "args": {...}}` out; `{"id": N, "ok": true, "data": ...}`,
`{"id": N, "ok": true}` or `{"id": N, "ok": false, "err": "<text>"}` back; `{"event": "<name>", "data": ...}` pushed
without an id. The first frame is `auth` with the token: a hub with sign-in off answers ok to any token, a hub with
it on answers "auth failed" to a wrong one and "auth required" to any other first command.

Keeping the socket alive (pings) and reconnecting after a drop are the coordinator's job; this class reports the
drop to its close listeners and fails the requests in flight.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable, Mapping
from typing import Any

import aiohttp

from .const import DEFAULT_PORT, REQUEST_TIMEOUT_S, WS_PATH

_LOGGER = logging.getLogger(__name__)

_AUTH_ERRORS = ("auth failed", "auth required")


class HubError(Exception):
    """The hub could not be reached, did not answer, or the socket closed."""


class AuthFailed(HubError):
    """The hub refused the token."""


class HubCommandError(HubError):
    """The hub answered `ok: false`; str() is its `err` text."""


class HubClient:
    def __init__(self, session: aiohttp.ClientSession, host: str, port: int = DEFAULT_PORT, token: str = "") -> None:
        self._session = session
        self.host = host
        self._url = f"ws://{host}:{port}{WS_PATH}"
        self._token = token
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task[None] | None = None
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._push_listeners: list[Callable[[str, Any], None]] = []
        self._close_listeners: list[Callable[[], None]] = []
        self._signed_in = False  # connect() finished: until then a drop is connect()'s to raise, not a listener's

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def connect(self) -> None:
        """Open the socket and sign in. Listeners stay across reconnects."""
        await self.close()
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT_S):
                ws = await self._session.ws_connect(self._url, heartbeat=None)
        except (aiohttp.ClientError, OSError, TimeoutError) as err:
            raise HubError(f"cannot connect to {self._url}: {err!r}") from err
        self._ws = ws
        self._reader = asyncio.create_task(self._read(ws), name=f"zhac reader {self._url}")
        try:
            await self.request("auth", {"token": self._token})
        except HubCommandError as err:
            await self.close()
            if str(err) in _AUTH_ERRORS:
                raise AuthFailed(str(err)) from err
            raise
        except BaseException:
            await self.close()
            raise
        self._signed_in = True

    async def request(self, cmd: str, args: Mapping[str, Any] | None = None, timeout: float = REQUEST_TIMEOUT_S) -> Any:
        """Send a command and return its `data` (or, with none, the reply without `id` and `ok`)."""
        ws = self._ws
        if ws is None or ws.closed:
            raise HubError("not connected")
        request_id = self._next_id
        self._next_id += 1
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future
        try:
            await ws.send_json({"id": request_id, "cmd": cmd, "args": dict(args or {})})
            reply = await asyncio.wait_for(future, timeout)
        except TimeoutError:
            raise HubError(f"{cmd}: no answer in {timeout} s") from None
        except (aiohttp.ClientError, ConnectionError) as err:
            raise HubError(f"{cmd}: {err!r}") from err
        finally:
            self._pending.pop(request_id, None)
        if not reply.get("ok"):
            raise HubCommandError(str(reply.get("err", "failed")))
        if "data" in reply:
            return reply["data"]
        return {k: v for k, v in reply.items() if k not in ("id", "ok")}

    def add_push_listener(self, cb: Callable[[str, Any], None]) -> Callable[[], None]:
        """Call cb(event, data) for every pushed event. Returns the function that removes it."""
        return self._add(self._push_listeners, cb)

    def add_close_listener(self, cb: Callable[[], None]) -> Callable[[], None]:
        """Call cb() when the hub drops a connected socket (not on close(), nor a connect() that fails).

        Returns the function that removes it.
        """
        return self._add(self._close_listeners, cb)

    async def close(self) -> None:
        """Close the socket. The close listeners are not told: this is the caller's own doing."""
        ws, self._ws = self._ws, None
        self._signed_in = False
        reader, self._reader = self._reader, None
        if reader:
            reader.cancel()
            await asyncio.wait([reader])
        self._fail_pending(HubError("connection closed"))
        if ws:
            await ws.close()

    @staticmethod
    def _add[T](listeners: list[T], cb: T) -> Callable[[], None]:
        listeners.append(cb)

        def remove() -> None:
            with contextlib.suppress(ValueError):
                listeners.remove(cb)

        return remove

    def _fail_pending(self, err: Exception) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(err)

    async def _read(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        try:
            async for msg in ws:
                if msg.type is aiohttp.WSMsgType.TEXT:
                    self._dispatch(msg.data)
                elif msg.type is aiohttp.WSMsgType.ERROR:
                    break
        except (aiohttp.ClientError, OSError) as err:
            _LOGGER.debug("hub socket failed: %r", err)
        finally:
            self._fail_pending(HubError("connection closed"))
            if self._ws is ws:  # the hub dropped it; close() would have cleared _ws first
                self._ws = None
                signed_in, self._signed_in = self._signed_in, False
                if signed_in:
                    for cb in list(self._close_listeners):
                        self._call(cb)

    def _dispatch(self, raw: str) -> None:
        try:
            frame = json.loads(raw)
        except ValueError:
            _LOGGER.debug("hub sent a frame that is not JSON: %.80s", raw)
            return
        if not isinstance(frame, dict):
            return
        request_id = frame.get("id")
        if isinstance(request_id, int) and (future := self._pending.get(request_id)):
            if not future.done():
                future.set_result(frame)
        elif "event" in frame:
            for cb in list(self._push_listeners):
                self._call(cb, frame["event"], frame.get("data"))

    @staticmethod
    def _call(cb: Callable[..., None], *args: Any) -> None:
        try:
            cb(*args)
        except Exception:
            _LOGGER.exception("listener %r failed", cb)
