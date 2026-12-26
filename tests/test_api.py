# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""HubClient against the fake hub: sign-in, requests, replies, pushes, a dropped socket."""

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import aiohttp
import pytest
from fake_hub import FakeHub, device_row, until

from custom_components.zhac.api import (
    AuthFailed,
    HubClient,
    HubCommandError,
    HubError,
    PairExpired,
    PairRefused,
    PairUnavailable,
    UnsupportedApi,
    async_hub_status,
    async_pair,
)

ConnectFn = Callable[..., Coroutine[Any, Any, HubClient]]

IEEE_A = "0x00124B0001000001"
IEEE_B = "0x00124B0001000002"
IEEE_C = "0x00124B0001000003"


@pytest.fixture
async def connect(session: aiohttp.ClientSession, fake_hub: FakeHub) -> AsyncIterator[ConnectFn]:
    """connect(token="") builds a HubClient on the fake hub and connects it; every client is closed at the end."""
    clients: list[HubClient] = []

    async def _connect(token: str = "") -> HubClient:
        client = HubClient(session, fake_hub.host, fake_hub.port, token)
        clients.append(client)
        await client.connect()
        return client

    yield _connect
    for client in clients:
        await client.close()


async def wait_for(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), 2)


async def test_auth_ok_with_token(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.token = "s3cret"
    client = await connect("s3cret")
    assert client.connected
    # signed in: a command other than auth is answered
    assert (await client.request("status.get"))["sku"] == "wired"


async def test_auth_failed_raises(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.token = "s3cret"
    with pytest.raises(AuthFailed, match="auth failed"):
        await connect("wrong")


async def test_signin_off_empty_token_ok(fake_hub: FakeHub, connect: ConnectFn) -> None:
    assert fake_hub.token is None
    client = await connect("")
    assert client.connected
    await client.request("ping")


async def test_connect_reads_the_api_version(fake_hub: FakeHub, connect: ConnectFn) -> None:
    client = await connect()
    assert client.api_version == "1.0"


async def test_hub_before_the_contract_connects_without_a_version(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.api_version = None  # a bare ok
    client = await connect()
    assert client.connected
    assert client.api_version is None


async def test_any_minor_of_major_1_connects(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.api_version = "1.9"
    client = await connect()
    assert client.connected
    assert client.api_version == "1.9"


async def test_future_major_raises_unsupported_api_and_closes(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.api_version = "2.0"
    with pytest.raises(UnsupportedApi) as raised:
        await connect()
    assert raised.value.version == "2.0"
    assert str(raised.value) == "2.0"
    assert isinstance(raised.value, HubError)
    await until(lambda: fake_hub.client_count == 0)  # the socket was closed, not left signed in


# The last: a major past the digit cap of the pattern, read as unreadable rather than overflowing int().
@pytest.mark.parametrize("value", ["abc", "2", "1.0.0", 1.0, "v1.0", "1234567890.0"])
async def test_unreadable_version_counts_as_before_the_contract_and_warns_once(
    fake_hub: FakeHub, connect: ConnectFn, caplog: pytest.LogCaptureFixture, value: object
) -> None:
    fake_hub.api_version = value
    client = await connect()
    assert client.api_version is None
    await client.close()
    await client.connect()  # the same client again: the warning is once per client
    assert client.api_version is None
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert repr(value) in warnings[0].getMessage()


async def test_connect_refused_raises_hub_error(session: aiohttp.ClientSession, unused_tcp_port: int) -> None:
    client = HubClient(session, "127.0.0.1", unused_tcp_port)
    with pytest.raises(HubError):
        await client.connect()
    assert not client.connected


async def test_request_returns_data(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    client = await connect()
    assert await client.request("device.get", {"ieee": IEEE_A}) == fake_hub.devices[IEEE_A]
    assert (await client.request("net.status"))["mac"] == "aa:bb:cc:dd:ee:ff"


async def test_request_without_data_returns_the_rest_of_the_reply(fake_hub: FakeHub, connect: ConnectFn) -> None:
    client = await connect()
    pong = await client.request("ping")
    assert pong["pong"] is True
    assert isinstance(pong["uptime_s"], int)
    assert "id" not in pong
    assert "ok" not in pong
    assert await client.request("zigbee.permit_join", {"duration": 60}) == {}


async def test_error_reply_raises_with_text(connect: ConnectFn) -> None:
    client = await connect()
    with pytest.raises(HubCommandError, match="bad ieee") as err:
        await client.request("device.get", {"ieee": "nope"})
    assert str(err.value) == "bad ieee"
    assert client.connected  # an error reply does not drop the socket


async def test_request_timeout_raises(fake_hub: FakeHub, connect: ConnectFn) -> None:
    client = await connect()
    fake_hub.silent_cmds.add("status.get")
    with pytest.raises(HubError, match="status"):
        await client.request("status.get", timeout=0.1)
    # the timed-out request leaves nothing behind: the next one is answered
    assert client.connected
    await client.request("ping")


async def test_push_listener_gets_event_and_data(fake_hub: FakeHub, connect: ConnectFn) -> None:
    client = await connect()
    got: list[tuple[str, Any]] = []
    seen = asyncio.Event()

    def on_push(event: str, data: Any) -> None:
        got.append((event, data))
        seen.set()

    remove = client.add_push_listener(on_push)
    await fake_hub.push("device_update", {"ieee": IEEE_A, "attrs": {"state": False}})
    await wait_for(seen)
    assert got == [("device_update", {"ieee": IEEE_A, "attrs": {"state": False}})]

    remove()
    remove()  # twice is fine
    seen.clear()
    await fake_hub.push("device_update", {})
    await client.request("ping")  # the push came first on the wire, so it has been read by now
    assert len(got) == 1


async def test_push_listener_error_does_not_stop_the_others(fake_hub: FakeHub, connect: ConnectFn) -> None:
    client = await connect()
    seen = asyncio.Event()

    def broken(event: str, data: Any) -> None:
        raise RuntimeError("listener bug")

    client.add_push_listener(broken)
    client.add_push_listener(lambda event, data: seen.set())
    await fake_hub.push("x", None)
    await wait_for(seen)
    assert (await client.request("ping"))["pong"]  # the reader survived


async def test_push_reaches_a_client_signed_in_with_a_token(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.token = "s3cret"
    client = await connect("s3cret")
    seen = asyncio.Event()
    client.add_push_listener(lambda event, data: seen.set())
    await fake_hub.push("x", None)
    await wait_for(seen)


async def test_close_listener_called_when_hub_drops(fake_hub: FakeHub, connect: ConnectFn) -> None:
    client = await connect()
    dropped = asyncio.Event()
    client.add_close_listener(dropped.set)
    await fake_hub.drop_clients()
    await wait_for(dropped)
    assert not client.connected
    with pytest.raises(HubError):
        await client.request("ping")


async def test_pending_request_fails_when_hub_drops(fake_hub: FakeHub, connect: ConnectFn) -> None:
    client = await connect()
    fake_hub.silent_cmds.add("status.get")
    pending = asyncio.create_task(client.request("status.get"))
    await asyncio.sleep(0.05)
    await fake_hub.drop_clients()
    with pytest.raises(HubError, match="closed"):
        await asyncio.wait_for(pending, 2)


async def test_close_listener_not_called_on_close(fake_hub: FakeHub, connect: ConnectFn) -> None:
    client = await connect()
    called: list[bool] = []
    client.add_close_listener(lambda: called.append(True))
    await client.close()
    assert not client.connected
    assert called == []


async def test_reconnect_keeps_the_listeners(fake_hub: FakeHub, connect: ConnectFn) -> None:
    client = await connect()
    dropped = asyncio.Event()
    client.add_close_listener(dropped.set)
    await fake_hub.drop_clients()
    await wait_for(dropped)
    await client.connect()
    assert client.connected
    dropped.clear()
    await fake_hub.drop_clients()
    await wait_for(dropped)


async def test_device_list_pages_follow_the_cursor(fake_hub: FakeHub, connect: ConnectFn) -> None:
    for ieee in (IEEE_C, IEEE_A, IEEE_B):
        fake_hub.devices[ieee] = device_row(ieee)
    fake_hub.page_size = 2
    client = await connect()

    rows = await client.request("device.list")
    assert [r["ieee"] for r in rows] == [IEEE_A, IEEE_B, IEEE_C]
    assert "exposes" not in rows[0]

    page = await client.request("device.list", {"cursor": "0x0"})
    assert [r["ieee"] for r in page["items"]] == [IEEE_A, IEEE_B]
    assert page["next_cursor"] == IEEE_B
    page = await client.request("device.list", {"cursor": page["next_cursor"]})
    assert [r["ieee"] for r in page["items"]] == [IEEE_C]
    assert "next_cursor" not in page


async def test_attr_set_is_recorded_and_queued_for_marked_devices(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.devices[IEEE_B] = device_row(IEEE_B)
    fake_hub.queued_ieee.add(IEEE_B)
    client = await connect()

    assert await client.request("device.attr.set", {"ieee": IEEE_A, "key": "state", "value": True}) == {}
    assert await client.request("device.attr.set", {"ieee": IEEE_B, "values": {"state": False}}) == {
        "status": "queued"
    }
    with pytest.raises(HubCommandError, match="device not found"):
        await client.request("device.attr.set", {"ieee": IEEE_C, "key": "state", "value": True})
    assert fake_hub.calls == [
        ("device.attr.set", {"ieee": IEEE_A, "key": "state", "value": True}),
        ("device.attr.set", {"ieee": IEEE_B, "values": {"state": False}}),
    ]


async def test_out_of_order_replies_reach_their_own_caller(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, "Lamp A")
    fake_hub.devices[IEEE_B] = device_row(IEEE_B, "Lamp B")
    fake_hub.hold_cmds.add("device.get")
    client = await connect()
    first = asyncio.create_task(client.request("device.get", {"ieee": IEEE_A}))
    second = asyncio.create_task(client.request("device.get", {"ieee": IEEE_B}))
    await fake_hub.wait_held(2)
    await fake_hub.release_held([1, 0])  # the second reply goes out first
    assert (await asyncio.wait_for(first, 2))["name"] == "Lamp A"
    assert (await asyncio.wait_for(second, 2))["name"] == "Lamp B"


async def test_push_never_resolves_a_pending_request(fake_hub: FakeHub, connect: ConnectFn) -> None:
    fake_hub.hold_cmds.add("status.get")
    client = await connect()
    got = asyncio.Event()
    client.add_push_listener(lambda event, data: got.set())
    pending = asyncio.create_task(client.request("status.get"))
    await fake_hub.wait_held(1)
    # even a payload that looks like a reply (an id, ok) is data of a push, not an answer
    await fake_hub.push("attr.changed", {"id": 1, "ok": True, "data": {"fw": "pushed"}})
    await wait_for(got)
    assert not pending.done()
    await fake_hub.release_held()
    assert (await asyncio.wait_for(pending, 2))["fw"] == fake_hub.status_data["fw"]


async def test_connect_failing_mid_auth_fires_no_close_listener(
    fake_hub: FakeHub, session: aiohttp.ClientSession
) -> None:
    """connect() raising is the caller's to handle; a close listener on top would be a second, racing signal."""
    fake_hub.hold_cmds.add("auth")
    client = HubClient(session, fake_hub.host, fake_hub.port)
    called: list[bool] = []
    client.add_close_listener(lambda: called.append(True))
    connecting = asyncio.create_task(client.connect())
    await fake_hub.wait_held(1)
    await fake_hub.drop_clients()
    with pytest.raises(HubError):
        await asyncio.wait_for(connecting, 2)
    await asyncio.sleep(0.05)
    assert called == []
    assert not client.connected


# -- pairing with the hub's button (REST, no token yet) ------------------------------------------------------------


async def test_pair_returns_the_token_once_approved(fake_hub: FakeHub, session: aiohttp.ClientSession) -> None:
    fake_hub.token = "s3cret"
    fake_hub.pair_script = ["pending", "pending", "approved"]
    token = await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01)
    assert token == "s3cret"
    assert fake_hub.pair_calls == [("POST", {})] + [("GET", fake_hub.pair_request_id)] * 3
    client = HubClient(session, fake_hub.host, fake_hub.port, token)  # and it is the token the hub accepts
    await client.connect()
    await client.close()


async def test_pair_expired_raises(fake_hub: FakeHub, session: aiohttp.ClientSession) -> None:
    fake_hub.token = "s3cret"
    fake_hub.pair_script = ["pending", "expired"]
    with pytest.raises(PairExpired):
        await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01)
    assert isinstance(PairExpired("x"), HubError)


async def test_pair_without_a_button_raises_unavailable(fake_hub: FakeHub, session: aiohttp.ClientSession) -> None:
    fake_hub.token = "s3cret"
    fake_hub.pair_button = False
    with pytest.raises(PairUnavailable):
        await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01)
    assert fake_hub.pair_calls == [("POST", {})]  # nothing polled
    assert isinstance(PairUnavailable("x"), HubError)


async def test_pair_with_sign_in_off_returns_empty_token(fake_hub: FakeHub, session: aiohttp.ClientSession) -> None:
    assert fake_hub.token is None
    assert await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01) == ""
    assert fake_hub.pair_calls == [("POST", {})]  # nothing to wait for


async def test_pair_busy_is_refused_with_its_own_reason(fake_hub: FakeHub, session: aiohttp.ClientSession) -> None:
    fake_hub.token = "s3cret"
    fake_hub.pair_busy = True  # another device's request holds the hub's slot
    with pytest.raises(PairRefused, match="pair_busy") as busy:
        await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01)
    assert busy.value.reason == "pair_busy"
    assert isinstance(busy.value, HubError)
    assert not isinstance(busy.value, PairUnavailable | PairExpired)


@pytest.mark.parametrize(("status", "reason"), [(429, "too_many_attempts"), (403, "cross_site")])
async def test_pair_refusals_have_their_own_reasons(
    fake_hub: FakeHub, session: aiohttp.ClientSession, status: int, reason: str
) -> None:
    fake_hub.token = "s3cret"
    fake_hub.pair_refusal = (status, reason)
    with pytest.raises(PairRefused) as refused:
        await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01)
    assert refused.value.reason == reason
    fake_hub.pair_refusal = None
    fake_hub.pair_script = ["pending"]
    fake_hub.pair_poll_refusal = (status, reason)  # and in the middle of the wait
    with pytest.raises(PairRefused) as midway:
        await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01)
    assert midway.value.reason == reason


@pytest.mark.parametrize("status", [404, 405])
async def test_pair_on_a_firmware_from_before_the_routes_is_unavailable(
    fake_hub: FakeHub, session: aiohttp.ClientSession, status: int
) -> None:
    fake_hub.token = "s3cret"
    fake_hub.pair_refusal = (status, "x")
    with pytest.raises(PairUnavailable):
        await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01)


async def test_pair_a_poll_the_hub_does_not_know_is_a_plain_hub_error(
    fake_hub: FakeHub, session: aiohttp.ClientSession
) -> None:
    fake_hub.token = "s3cret"
    fake_hub.pair_script = ["pending"]
    fake_hub.pair_poll_refusal = (404, "unknown_request")  # the hub forgot the request: not "no pairing here"
    with pytest.raises(HubError, match="unknown_request") as lost:
        await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01)
    assert not isinstance(lost.value, PairUnavailable | PairRefused)


async def test_hub_status_is_read_without_a_token(fake_hub: FakeHub, session: aiohttp.ClientSession) -> None:
    fake_hub.token = "s3cret"
    status = await async_hub_status(session, fake_hub.host, fake_hub.port)
    assert status["auth_enabled"] is True
    assert status["pair_button"] is True
    assert fake_hub.refused_sign_ins == []  # no sign-in was tried
    fake_hub.token = None
    assert (await async_hub_status(session, fake_hub.host, fake_hub.port))["auth_enabled"] is False


async def test_hub_status_of_a_hub_that_is_not_there_is_a_hub_error(
    fake_hub: FakeHub, session: aiohttp.ClientSession, unused_tcp_port_factory: Callable[[], int]
) -> None:
    with pytest.raises(HubError):
        await async_hub_status(session, fake_hub.host, unused_tcp_port_factory())


async def test_pair_gives_up_when_nobody_presses_the_button(fake_hub: FakeHub, session: aiohttp.ClientSession) -> None:
    fake_hub.token = "s3cret"
    fake_hub.pair_script = ["pending"]
    with pytest.raises(HubError, match="no answer") as late:
        await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01, timeout_s=0.1)
    assert not isinstance(late.value, PairExpired)


async def test_pair_never_puts_the_token_in_an_error_or_a_log(
    fake_hub: FakeHub, session: aiohttp.ClientSession, caplog: pytest.LogCaptureFixture
) -> None:
    fake_hub.token = "s3cret-token-value"
    caplog.set_level(logging.DEBUG)
    assert await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01) == "s3cret-token-value"
    fake_hub.pair_busy = True
    with pytest.raises(HubError) as err:
        await async_pair(session, fake_hub.host, fake_hub.port, poll_s=0.01)
    assert "s3cret-token-value" not in str(err.value) + caplog.text


async def test_pair_an_unreachable_hub_is_a_hub_error(
    fake_hub: FakeHub, session: aiohttp.ClientSession, unused_tcp_port_factory: Callable[[], int]
) -> None:
    with pytest.raises(HubError):
        await async_pair(session, fake_hub.host, unused_tcp_port_factory(), poll_s=0.01)
