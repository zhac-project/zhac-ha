# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""The hub's WebSocket API: one socket, requests matched to replies by id, pushes to listeners.

Frames (ws_bridge.cpp): `{"id": N, "cmd": "<verb>", "args": {...}}` out; `{"id": N, "ok": true, "data": ...}`,
`{"id": N, "ok": true}` or `{"id": N, "ok": false, "err": "<text>"}` back; `{"event": "<name>", "data": ...}` pushed
without an id. The first frame is `auth` with the token: a hub with sign-in off answers ok to any token, a hub with
it on answers "auth failed" to a wrong one and "auth required" to any other first command. The ok carries the hub's
`api_version` ("MAJOR.MINOR") in its `data`; a hub from before the API contract sends a bare ok, read as 1.0.

Keeping the socket alive (pings) and reconnecting after a drop are the coordinator's job; this class reports the
drop to its close listeners and fails the requests in flight.

`async_pair` is the way to the token without typing it: two REST calls the hub answers without a token
(`POST /api/auth/pair`, then `GET /api/auth/pair/<request_id>`), the second of which hands the token over once, after
the owner has held the hub's button for 3 to 10 seconds. The token never goes into an exception or a log line.
"""

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Callable, Mapping
from typing import Any

import aiohttp

from .const import DEFAULT_PORT, PAIR_PATH, REQUEST_TIMEOUT_S, STATUS_PATH, SUPPORTED_API_MAJOR, WS_PATH

_LOGGER = logging.getLogger(__name__)

_AUTH_ERRORS = ("auth failed", "auth required")
_PAIR_ID = re.compile(r"[0-9a-f]{32}")  # the hub's request id; it goes into a URL, so nothing else is accepted
_API_VERSION = re.compile(r"([0-9]{1,6})\.[0-9]+")  # the major is capped so that int() never meets a huge number


class HubError(Exception):
    """The hub could not be reached, did not answer, or the socket closed."""


class AuthFailed(HubError):
    """The hub refused the token."""


class HubCommandError(HubError):
    """The hub answered `ok: false`; str() is its `err` text."""


class PairUnavailable(HubError):
    """The hub has no pairing button (501): the board has none, or its pin is not set."""


class PairExpired(HubError):
    """The hub's minute ran out before anyone held its button."""


class PairRefused(HubError):
    """The hub refused to pair; `reason` is the config flow's error key: pair_busy, too_many_attempts or cross_site.

    `pair_busy` is not this client's request: another device is waiting for the hub's button, so the owner must not
    press it.
    """

    def __init__(self, reason: str, text: str) -> None:
        super().__init__(text)
        self.reason = reason


# ponytail: the config flow reports this as cannot_connect (a HubError); a message of its own once a major 2 exists.
class UnsupportedApi(HubError):
    """The hub speaks an API major this integration does not know. `version`: its "MAJOR.MINOR"; also the str()."""

    def __init__(self, version: str) -> None:
        super().__init__(version)
        self.version = version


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
        self._warned_version = False  # an API version it cannot read was logged: once per client
        self.api_version: str | None = None  # the auth reply's data.api_version; None: from before the contract, as 1.0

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
            version = self._read_api_version(await self.request("auth", {"token": self._token}))
        except HubCommandError as err:
            await self.close()
            if str(err) in _AUTH_ERRORS:
                raise AuthFailed(str(err)) from err
            raise
        except BaseException:
            await self.close()
            raise
        self.api_version = version
        self._signed_in = True

    def _read_api_version(self, data: Any) -> str | None:
        """The auth reply's `data.api_version`; None for a hub from before the contract. Raises UnsupportedApi."""
        version = data.get("api_version") if isinstance(data, dict) else None
        if version is None:
            return None
        if isinstance(version, str) and (match := _API_VERSION.fullmatch(version)):
            if int(match[1]) > SUPPORTED_API_MAJOR:
                raise UnsupportedApi(version)
            return version
        if not self._warned_version:
            self._warned_version = True
            _LOGGER.warning(
                "the ZHAC hub at %s sent an API version it cannot read (%r): treating it as an older hub",
                self.host,
                version,
            )
        return None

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


_PAIR_REFUSALS = {409: "pair_busy", 429: "too_many_attempts", 403: "cross_site"}  # status -> the flow's error key


async def async_hub_status(session: aiohttp.ClientSession, host: str, port: int = DEFAULT_PORT) -> dict[str, Any]:
    """The hub's public `GET /api/status`: what its sign-in page needs (`auth_enabled`, `pair_button`), asked without a
    token, so a refused sign-in is not counted against this address. Raises HubError."""
    try:
        timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S)
        async with session.get(f"http://{host}:{port}{STATUS_PATH}", timeout=timeout) as resp:
            body = await resp.json(content_type=None) if resp.status == 200 else None
    except TimeoutError:  # before OSError: it is one
        raise HubError(f"status: no answer in {REQUEST_TIMEOUT_S} s") from None
    except (aiohttp.ClientError, OSError, ValueError) as err:
        raise HubError(f"status: {err!r}") from err
    if not isinstance(body, dict):
        raise HubError("status: the hub's answer is not what a ZHAC hub says")
    return body


async def _pair_call(session: aiohttp.ClientSession, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
    """One of the hub's pairing calls: its JSON answer. 501 is PairUnavailable, any other non-200 a HubError."""
    async with session.request(method, url, timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_S), **kwargs) as resp:
        try:
            body = await resp.json(content_type=None)
        except ValueError:
            body = None
        answer = body if isinstance(body, dict) else {}
        if resp.status != 200:
            error = answer.get("error")  # the hub's fixed texts: no_button, pair_busy, unknown_request, ...
            text = f"pair: {str(error)[:60] if isinstance(error, str) and error else f'HTTP {resp.status}'}"
            # 501: this board has no button. 404/405 on the ask: a firmware from before the pairing routes.
            if resp.status == 501 or (method == "POST" and resp.status in (404, 405)):
                raise PairUnavailable(text)
            if reason := _PAIR_REFUSALS.get(resp.status):
                raise PairRefused(reason, text)
            raise HubError(text)
        if not answer:
            raise HubError("pair: the hub's answer is not what a ZHAC hub says")
        return answer


async def async_pair(
    session: aiohttp.ClientSession,
    host: str,
    port: int = DEFAULT_PORT,
    poll_s: float = 1.0,
    timeout_s: float = 70.0,
) -> str:
    """Ask the hub to pair and wait for its owner to hold the hub's button; the API token, once it is handed over.

    "" when the hub has sign-in off (nothing to pair). Raises PairUnavailable (no button on this hub), PairExpired (the
    hub's minute passed without a hold) or HubError (busy, locked out, unreachable, or `timeout_s` passed).
    """
    base = f"http://{host}:{port}{PAIR_PATH}"
    try:
        async with asyncio.timeout(timeout_s):
            asked = await _pair_call(session, "POST", base, json={})
            if asked.get("auth") is False:
                return ""
            request_id = asked.get("request_id")
            if not isinstance(request_id, str) or not _PAIR_ID.fullmatch(request_id):
                raise HubError("pair: the hub's answer is not what a ZHAC hub says")
            while True:
                answer = await _pair_call(session, "GET", f"{base}/{request_id}")
                status = answer.get("status")
                if status == "approved":
                    token = answer.get("token")
                    if not isinstance(token, str):
                        raise HubError("pair: the hub's answer is not what a ZHAC hub says")
                    return token
                if status == "expired":
                    raise PairExpired("pair: the hub's button was not held in time")
                await asyncio.sleep(poll_s)  # "pending"
    except TimeoutError:  # before OSError: it is one
        raise HubError(f"pair: no answer in {timeout_s} s") from None
    except (aiohttp.ClientError, OSError) as err:
        raise HubError(f"pair: {err!r}") from err
