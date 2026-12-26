# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""ZhacHub against the fake hub: snapshot, pushes, commands, keepalive and reconnect."""

import asyncio
import itertools
import logging
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import aiohttp
import pytest
from fake_hub import FakeHub, device_row

from custom_components.zhac import hub as hub_module
from custom_components.zhac.api import AuthFailed, HubClient, HubCommandError, HubError
from custom_components.zhac.hub import ZhacHub

StartFn = Callable[..., Coroutine[Any, Any, ZhacHub]]

IEEE_A = "0x00124B0001000001"
IEEE_B = "0x00124B0001000002"
IEEE_C = "0x00124B0001000003"
HEX_A = "00124b0001000001"
HEX_B = "00124b0001000002"
HEX_C = "00124b0001000003"

ACTION_EXPOSE = {"name": "action", "type": "enum", "access": 1, "values": ["single", "double"]}


@pytest.fixture
async def start_hub(session: aiohttp.ClientSession, fake_hub: FakeHub) -> AsyncIterator[StartFn]:
    """start_hub(token="") builds a ZhacHub on the fake hub and starts it; every hub is stopped at the end."""
    hubs: list[ZhacHub] = []

    async def _start(token: str = "") -> ZhacHub:
        hub = ZhacHub(lambda: HubClient(session, fake_hub.host, fake_hub.port, token))
        hubs.append(hub)
        await hub.async_start()
        return hub

    yield _start
    for hub in hubs:
        await hub.async_stop()


@pytest.fixture
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keepalive, ping timeout, back-off and the wait before a refused token is tried again, in milliseconds."""
    monkeypatch.setattr(hub_module, "KEEPALIVE_S", 0.05)
    monkeypatch.setattr(hub_module, "REQUEST_TIMEOUT_S", 0.2)
    monkeypatch.setattr(hub_module, "RECONNECT_MIN_S", 0.01)
    monkeypatch.setattr(hub_module, "RECONNECT_MAX_S", 0.04)
    monkeypatch.setattr(hub_module, "AUTH_RETRY_S", 0.1)


async def until(condition: Callable[[], object]) -> None:
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0.005)


def watch_devices(hub: ZhacHub) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []
    hub.add_device_listener(lambda kind, ieee_hex: seen.append((kind, ieee_hex)))
    return seen


def watch_availability(hub: ZhacHub) -> list[bool]:
    seen: list[bool] = []
    hub.add_availability_listener(lambda: seen.append(hub.connected))
    return seen


def watch_state(hub: ZhacHub, ieee_hex: str) -> list[bool]:
    seen: list[bool] = []
    hub.add_state_listener(ieee_hex, lambda: seen.append(True))
    return seen


async def test_snapshot_pages_through_cursor(fake_hub: FakeHub, start_hub: StartFn) -> None:
    for n in range(1, 6):
        ieee = f"0x00124B000100000{n}"
        fake_hub.devices[ieee] = device_row(ieee, f"Lamp {n}")
    fake_hub.page_size = 2
    hub = await start_hub()
    assert sorted(hub.devices) == [f"00124b000100000{n}" for n in range(1, 6)]
    assert hub.devices["00124b0001000004"].name == "Lamp 4"
    assert hub.connected


async def test_snapshot_reads_hub_info_and_device_fields(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, "Lamp", attrs={"state": True, "brightness": 7})
    fake_hub.devices[IEEE_B] = device_row(IEEE_B, "Hub I/O", offline=True, local=True, vendor="ZHAC", model="IO")
    hub = await start_hub()

    assert hub.info is not None
    assert (hub.info.mac, hub.info.fw, hub.info.sku, hub.info.target, hub.info.hostname, hub.info.host) == (
        "aa:bb:cc:dd:ee:ff",
        "v2026121601",
        "wired",
        "esp32s31",
        "zhac-test",
        fake_hub.host,
    )
    lamp = hub.devices[HEX_A]
    assert (lamp.ieee, lamp.ieee_hex, lamp.name, lamp.vendor, lamp.model) == (
        IEEE_A,
        HEX_A,
        "Lamp",
        "IKEA",
        "LED1545G12",
    )
    assert (lamp.local, lamp.offline) == (False, False)  # the hub leaves both keys out when false
    assert lamp.attrs == {"state": True, "brightness": 7}
    assert [(s.platform, s.key) for s in lamp.specs] == [("switch", "state")]
    io = hub.devices[HEX_B]
    assert (io.local, io.offline, io.vendor, io.model) == (True, True, "ZHAC", "IO")


async def test_start_without_sign_in_token_raises_auth_failed(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.token = "s3cret"
    with pytest.raises(AuthFailed):
        await start_hub()


async def test_start_on_a_dead_port_raises_hub_error(
    session: aiohttp.ClientSession, unused_tcp_port: int, socket_enabled: None
) -> None:
    hub = ZhacHub(lambda: HubClient(session, "127.0.0.1", unused_tcp_port))
    with pytest.raises(HubError):
        await hub.async_start()
    assert not hub.connected


async def test_start_fails_when_the_socket_drops_mid_snapshot_and_leaves_no_connection(
    fake_hub: FakeHub, session: aiohttp.ClientSession
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.hold_cmds.add("device.get")
    client = HubClient(session, fake_hub.host, fake_hub.port)
    hub = ZhacHub(lambda: client)
    starting = asyncio.create_task(hub.async_start())
    await fake_hub.wait_held(1)
    await fake_hub.drop_clients()
    with pytest.raises(HubError):
        await asyncio.wait_for(starting, 2)
    assert not client.connected
    assert not hub.connected
    await hub.async_stop()  # nothing left to stop, and no retry loop behind the failed start
    await asyncio.sleep(0.05)
    assert fake_hub.client_count == 0


async def test_snapshot_skips_a_device_that_is_gone_since_the_list(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.devices[IEEE_B] = device_row(IEEE_B)
    fake_hub.hold_cmds.add("device.get")
    starting = asyncio.create_task(start_hub())
    await fake_hub.wait_held(1)  # the get of the first device; the list is behind us
    del fake_hub.devices[IEEE_B]
    fake_hub.hold_cmds.clear()
    await fake_hub.release_held()
    hub = await asyncio.wait_for(starting, 2)
    assert list(hub.devices) == [HEX_A]


async def test_a_refused_device_get_fails_the_snapshot_and_never_drops_a_device(
    fake_hub: FakeHub, start_hub: StartFn, fast: None
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.error_cmds["device.get"] = "oom"
    with pytest.raises(HubCommandError, match="oom"):
        await start_hub()
    del fake_hub.error_cmds["device.get"]

    hub = await start_hub()
    devs, avail = watch_devices(hub), watch_availability(hub)
    fake_hub.error_cmds["device.get"] = "oom"  # the hub is short of memory when the retry reads it again
    await fake_hub.drop_clients()
    await until(lambda: avail == [False])
    await asyncio.sleep(0.15)  # several retries, all refused
    assert HEX_A in hub.devices
    assert devs == []
    del fake_hub.error_cmds["device.get"]
    await until(lambda: avail == [False, True])
    assert devs == [("updated", HEX_A)]


async def test_attr_changed_updates_and_notifies(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.devices[IEEE_B] = device_row(IEEE_B)
    hub = await start_hub()
    a, b = watch_state(hub, HEX_A), watch_state(hub, HEX_B)

    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "state", "value": False, "nwk": 1, "ep": 1})
    await until(lambda: a)
    assert hub.devices[HEX_A].attrs["state"] is False
    assert hub.devices[HEX_B].attrs["state"] is True
    assert b == []


async def test_attr_changed_for_an_unknown_device_or_junk_is_ignored(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    hub = await start_hub()
    a = watch_state(hub, HEX_A)
    devs = watch_devices(hub)

    await fake_hub.push("attr.changed", {"ieee": IEEE_C, "key": "state", "value": False})
    await fake_hub.push("attr.changed", {"ieee": "not-an-ieee", "key": "state", "value": False})
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "state"})  # no value: a type the hub cannot encode
    await fake_hub.push("attr.changed", None)
    await fake_hub.push("attr.bulk", {"ieee": IEEE_A})  # not a list
    await fake_hub.push("attr.bulk", [{"ieee": IEEE_C, "offline": True, "attrs": {}}, 7])
    await fake_hub.push("mystery", {"ieee": IEEE_A})
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "state", "value": False})  # the marker: read last
    await until(lambda: a)
    assert a == [True]
    assert hub.devices[HEX_A].attrs["state"] is False
    assert hub.connected
    assert list(hub.devices) == [HEX_A]
    assert devs == []


async def test_attr_bulk_sets_offline(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, offline=True)
    fake_hub.devices[IEEE_B] = device_row(IEEE_B)
    hub = await start_hub()
    a, b = watch_state(hub, HEX_A), watch_state(hub, HEX_B)
    assert hub.devices[HEX_A].offline

    await fake_hub.push(
        "attr.bulk",
        [
            {"ieee": IEEE_A, "last_seen": 1, "offline": False, "attrs": {}},
            {"ieee": IEEE_B, "offline": True, "attrs": {"state": False, "battery": 80}},
            {"ieee": IEEE_C, "offline": True, "attrs": {}},
        ],
    )
    await until(lambda: a and b)
    assert not hub.devices[HEX_A].offline
    assert hub.devices[HEX_B].offline
    assert hub.devices[HEX_B].attrs == {"state": False, "battery": 80}


async def test_attr_bulk_without_offline_leaves_the_flag(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, offline=True)
    hub = await start_hub()
    a = watch_state(hub, HEX_A)
    await fake_hub.push("attr.bulk", [{"ieee": IEEE_A, "attrs": {"state": False}}])
    await until(lambda: a)
    assert hub.devices[HEX_A].offline
    assert hub.devices[HEX_A].attrs["state"] is False


async def test_device_added_fetches_and_notifies(fake_hub: FakeHub, start_hub: StartFn) -> None:
    hub = await start_hub()
    devs = watch_devices(hub)
    fake_hub.devices[IEEE_C] = device_row(IEEE_C, "New lamp")
    await fake_hub.push("device.added", {"ieee": IEEE_C, "friendly": "New lamp", "name": "New lamp"})
    await until(lambda: devs)
    assert devs == [("added", HEX_C)]
    assert hub.devices[HEX_C].name == "New lamp"
    assert hub.devices[HEX_C].specs  # the exposes came with device.get


async def test_device_added_again_updates_the_known_device(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, "Lamp")
    hub = await start_hub()
    devs = watch_devices(hub)
    known = hub.devices[HEX_A]
    fake_hub.devices[IEEE_A]["name"] = "Renamed"  # a rejoin
    await fake_hub.push("device.added", {"ieee": IEEE_A, "friendly": "Renamed", "name": "Renamed"})
    await until(lambda: devs)
    assert devs == [("updated", HEX_A)]
    assert hub.devices[HEX_A] is known  # entities that hold the device see the change
    assert known.name == "Renamed"


async def test_device_added_for_a_device_the_hub_no_longer_has_is_dropped(
    fake_hub: FakeHub, start_hub: StartFn
) -> None:
    hub = await start_hub()
    devs = watch_devices(hub)
    await fake_hub.push("device.added", {"ieee": IEEE_C, "friendly": "x", "name": "x"})  # the fake does not know it
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    await fake_hub.push("device.added", {"ieee": IEEE_A, "friendly": "x", "name": "x"})
    await until(lambda: devs)
    assert devs == [("added", HEX_A)]
    assert list(hub.devices) == [HEX_A]
    assert hub.connected


async def test_device_removed_during_its_get_cancels_the_add(fake_hub: FakeHub, start_hub: StartFn) -> None:
    hub = await start_hub()
    devs = watch_devices(hub)
    fake_hub.devices[IEEE_C] = device_row(IEEE_C)
    fake_hub.hold_cmds.add("device.get")
    await fake_hub.push("device.added", {"ieee": IEEE_C, "friendly": "x", "name": "x"})
    await fake_hub.wait_held(1)
    await fake_hub.push("device.removed", {"ieee": IEEE_C})
    fake_hub.hold_cmds.clear()
    await fake_hub.release_held()  # the reply is already on its way: it must not bring the device back
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    await fake_hub.push("device.added", {"ieee": IEEE_A, "friendly": "x", "name": "x"})
    await until(lambda: devs)
    assert devs == [("added", HEX_A)]
    assert HEX_C not in hub.devices


async def test_device_removed_notifies(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.devices[IEEE_B] = device_row(IEEE_B)
    hub = await start_hub()
    devs = watch_devices(hub)
    await fake_hub.push("device.removed", {"ieee": IEEE_A})
    await fake_hub.push("device.removed", {"ieee": IEEE_C})  # unknown: ignored
    await fake_hub.push("device.removed", {"ieee": IEEE_B})
    await until(lambda: len(devs) == 2)
    assert devs == [("removed", HEX_A), ("removed", HEX_B)]
    assert hub.devices == {}


async def test_action_push_calls_action_listener(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A, "Remote", exposes=[ACTION_EXPOSE], attrs={})
    hub = await start_hub()
    actions: list[tuple[str, str, str]] = []
    hub.add_action_listener(lambda ieee_hex, key, value: actions.append((ieee_hex, key, value)))
    a = watch_state(hub, HEX_A)

    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "battery", "value": 90})  # not an event key
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": ""})  # the press is over
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "single"})
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "action", "value": "single"})  # twice in a row
    await until(lambda: len(a) == 4)
    assert actions == [(HEX_A, "action", "single"), (HEX_A, "action", "single")]
    assert hub.devices[HEX_A].attrs["action"] == "single"


async def test_listeners_can_be_removed_and_a_broken_one_does_not_stop_the_rest(
    fake_hub: FakeHub, start_hub: StartFn
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    hub = await start_hub()
    gone: list[bool] = []
    kept: list[bool] = []
    remove = hub.add_state_listener(HEX_A, lambda: gone.append(True))
    hub.add_state_listener(HEX_A, lambda: 1 / 0)
    hub.add_state_listener(HEX_A, lambda: kept.append(True))
    remove()
    remove()  # twice is fine
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "state", "value": False})
    await until(lambda: kept)
    assert gone == []
    assert hub.devices[HEX_A].attrs["state"] is False


async def test_reconnect_restores_state(fake_hub: FakeHub, start_hub: StartFn, fast: None) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.devices[IEEE_B] = device_row(IEEE_B)
    hub = await start_hub()
    devs, avail, a = watch_devices(hub), watch_availability(hub), watch_state(hub, HEX_A)

    fake_hub.devices[IEEE_A]["attrs"]["state"] = False  # changed while the socket was down: no push reached the hub
    await fake_hub.drop_clients()
    await until(lambda: avail == [False, True])

    assert hub.connected
    assert hub.devices[HEX_A].attrs["state"] is False
    assert sorted(devs) == [("updated", HEX_A), ("updated", HEX_B)]  # nothing "added" twice
    assert a  # the entities of a known device are told to read their state again
    # the new socket is live: pushes arrive again
    await fake_hub.push("attr.changed", {"ieee": IEEE_B, "key": "state", "value": False})
    await until(lambda: hub.devices[HEX_B].attrs["state"] is False)


async def test_reconnect_reports_gone_and_new_devices(fake_hub: FakeHub, start_hub: StartFn, fast: None) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.devices[IEEE_B] = device_row(IEEE_B)
    hub = await start_hub()
    devs, avail = watch_devices(hub), watch_availability(hub)

    del fake_hub.devices[IEEE_B]
    fake_hub.devices[IEEE_C] = device_row(IEEE_C)
    await fake_hub.drop_clients()
    await until(lambda: avail == [False, True])

    assert sorted(devs) == [("added", HEX_C), ("removed", HEX_B), ("updated", HEX_A)]
    assert sorted(hub.devices) == [HEX_A, HEX_C]


async def test_availability_goes_false_before_the_retry_and_true_after_the_snapshot(
    fake_hub: FakeHub, start_hub: StartFn, fast: None
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    hub = await start_hub()
    states: list[tuple[bool, bool]] = []  # (hub.connected, the device is there to read) at each notification
    hub.add_availability_listener(lambda: states.append((hub.connected, HEX_A in hub.devices)))
    await fake_hub.drop_clients()
    await until(lambda: len(states) == 2)
    assert states == [(False, True), (True, True)]  # the old state stays readable while the hub is away


async def test_back_off_doubles_up_to_the_cap(
    fake_hub: FakeHub, session: aiohttp.ClientSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hub_module, "RECONNECT_MIN_S", 0.02)
    monkeypatch.setattr(hub_module, "RECONNECT_MAX_S", 0.05)
    attempts: list[float] = []

    class DownClient(HubClient):
        """Refuses its first five reconnects, as a hub that is still booting would."""

        async def connect(self) -> None:
            attempts.append(asyncio.get_running_loop().time())
            if 1 <= len(attempts) - 1 < 6:
                raise HubError("down")
            await super().connect()

    hub = ZhacHub(lambda: DownClient(session, fake_hub.host, fake_hub.port))
    await hub.async_start()
    avail = watch_availability(hub)
    await fake_hub.drop_clients()
    try:
        await until(lambda: avail == [False, True])
    finally:
        await hub.async_stop()
    gaps = [later - earlier for earlier, later in itertools.pairwise(attempts[1:])]
    assert len(gaps) == 5
    assert gaps[0] >= 0.8 * 0.04  # the second wait: 0.02 s doubled
    assert min(gaps[1:]) >= 0.8 * 0.04  # 0.05 s at the cap
    assert max(gaps) < 0.3  # never the 0.16 s, 0.32 s, 0.64 s of a doubling without a cap


async def test_auth_failure_on_reconnect_is_tried_once_more_then_calls_listener(
    fake_hub: FakeHub, start_hub: StartFn, fast: None
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    hub = await start_hub()
    failed: list[bool] = []
    hub.add_auth_failed_listener(lambda: failed.append(True))
    avail = watch_availability(hub)

    fake_hub.token = "rotated"  # the sign-in token changed while the hub was away
    await fake_hub.drop_clients()
    await until(lambda: fake_hub.refused_sign_ins)
    assert failed == []  # a lockout of this address would refuse the right token too: wait it out first
    await until(lambda: failed)
    await asyncio.sleep(0.3)  # several back-off periods: it must not try again (the hub locks out wrong tokens)
    assert failed == [True]
    first, second = fake_hub.refused_sign_ins  # two tries, AUTH_RETRY_S apart: never a lockout of their own
    assert second - first >= 0.8 * hub_module.AUTH_RETRY_S
    assert avail == [False]
    assert not hub.connected


async def test_unsupported_api_on_reconnect_stops_and_calls_the_listener(
    fake_hub: FakeHub, start_hub: StartFn, fast: None
) -> None:
    hub = await start_hub()
    got: list[str] = []
    hub.add_unsupported_api_listener(got.append)
    avail = watch_availability(hub)

    fake_hub.api_version = "3.1"  # the hub was updated while it was away
    await fake_hub.drop_clients()
    await until(lambda: got == ["3.1"])
    await asyncio.sleep(0.3)  # several back-off periods: no further try
    assert got == ["3.1"]
    assert avail == [False]
    assert not hub.connected


async def test_a_token_refused_on_reconnect_works_once_the_lockout_is_over(
    fake_hub: FakeHub, start_hub: StartFn, fast: None
) -> None:
    hub = await start_hub()
    failed: list[bool] = []
    hub.add_auth_failed_listener(lambda: failed.append(True))
    avail = watch_availability(hub)

    fake_hub.token = "locked-out"  # the hub refuses every token from this address for a while
    await fake_hub.drop_clients()
    await until(lambda: fake_hub.refused_sign_ins)
    fake_hub.token = None  # the lockout is over
    await until(lambda: avail == [False, True])
    assert failed == []
    assert len(fake_hub.refused_sign_ins) == 1


async def test_a_refused_status_reply_leaves_fw_sku_and_target_unknown(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.error_cmds["status.get"] = "oom"
    hub = await start_hub()
    assert hub.info is not None
    assert (hub.info.mac, hub.info.fw, hub.info.sku, hub.info.target) == ("aa:bb:cc:dd:ee:ff", None, None, None)
    assert list(hub.devices) == [HEX_A]
    fake_hub.error_cmds["net.status"] = "oom"  # the MAC is the hub's identity: no snapshot without it
    with pytest.raises(HubCommandError, match="oom"):
        await start_hub()


async def test_an_unexpected_reconnect_error_is_logged_with_its_traceback(
    fake_hub: FakeHub, start_hub: StartFn, fast: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    hub = await start_hub()
    avail = watch_availability(hub)
    read_hub = ZhacHub._read_hub
    reads = 0

    async def broken_once(client: HubClient) -> Any:
        nonlocal reads
        reads += 1
        if reads == 1:
            raise RuntimeError("a bug, not the link")
        return await read_hub(client)

    monkeypatch.setattr(ZhacHub, "_read_hub", staticmethod(broken_once))
    await fake_hub.drop_clients()
    await until(lambda: avail == [False, True])  # it outlives the bug
    [record] = [r for r in caplog.records if r.getMessage().startswith("reconnect failed")]
    assert record.levelno == logging.WARNING
    assert record.exc_info is not None


async def test_set_applied_returns_true(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    hub = await start_hub()
    assert await hub.async_set(HEX_A, {"state": False, "brightness": 10}) is True
    assert fake_hub.calls == [("device.attr.set", {"ieee": IEEE_A, "values": {"state": False, "brightness": 10}})]


async def test_set_queued_returns_false(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    fake_hub.queued_ieee.add(IEEE_A)
    hub = await start_hub()
    assert await hub.async_set(HEX_A, {"state": True}) is False


async def test_set_refused_raises(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    hub = await start_hub()
    del fake_hub.devices[IEEE_A]  # the hub forgot it: "device not found"
    with pytest.raises(HubCommandError, match="device not found"):
        await hub.async_set(HEX_A, {"state": True})
    with pytest.raises(HubCommandError, match="device not found"):  # one the hub never listed
        await hub.async_set(HEX_C, {"state": True})


async def test_permit_join_sends_the_duration_and_the_hub_checks_it(fake_hub: FakeHub, start_hub: StartFn) -> None:
    hub = await start_hub()
    await hub.async_permit_join(60)
    await hub.async_permit_join(0)
    assert fake_hub.calls == [("zigbee.permit_join", {"duration": 60}), ("zigbee.permit_join", {"duration": 0})]
    with pytest.raises(HubCommandError, match="duration"):
        await hub.async_permit_join(255)


async def test_commands_while_the_hub_is_away_raise_hub_error(fake_hub: FakeHub, start_hub: StartFn) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    hub = await start_hub()
    await hub.async_stop()
    with pytest.raises(HubError):
        await hub.async_set(HEX_A, {"state": True})
    with pytest.raises(HubError):
        await hub.async_permit_join(10)


async def test_keepalive_pings_while_the_hub_answers(fake_hub: FakeHub, start_hub: StartFn, fast: None) -> None:
    hub = await start_hub()
    avail = watch_availability(hub)
    await until(lambda: fake_hub.pings >= 3)
    assert hub.connected
    assert avail == []


async def test_ping_timeout_triggers_reconnect(fake_hub: FakeHub, start_hub: StartFn, fast: None) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    hub = await start_hub()
    avail: list[bool] = []

    def on_availability() -> None:
        avail.append(hub.connected)
        fake_hub.silent_cmds.discard("ping")  # the hub is back to answering by the time the retry signs in

    hub.add_availability_listener(on_availability)
    fake_hub.silent_cmds.add("ping")  # the hub stops answering
    await until(lambda: avail == [False, True])
    assert hub.connected
    assert hub.devices[HEX_A].attrs == {"state": True}


async def test_pushes_during_the_snapshot_are_applied_after_it(
    fake_hub: FakeHub, start_hub: StartFn, fast: None
) -> None:
    fake_hub.devices[IEEE_A] = device_row(IEEE_A)
    hub = await start_hub()
    avail = watch_availability(hub)

    fake_hub.hold_cmds.add("device.get")
    await fake_hub.drop_clients()
    await fake_hub.wait_held(1)  # the retry's device.get is answered with state True, and not yet delivered
    await fake_hub.push("attr.changed", {"ieee": IEEE_A, "key": "state", "value": False})
    fake_hub.hold_cmds.clear()
    await fake_hub.release_held()
    await until(lambda: avail == [False, True])
    assert hub.devices[HEX_A].attrs["state"] is False  # not lost to the older device.get reply


async def test_stop_ends_the_connection_and_the_retries(fake_hub: FakeHub, start_hub: StartFn, fast: None) -> None:
    hub = await start_hub()
    avail = watch_availability(hub)
    await hub.async_stop()
    await hub.async_stop()  # twice is fine
    assert not hub.connected
    await until(lambda: fake_hub.client_count == 0)
    pings = fake_hub.pings
    await asyncio.sleep(0.2)
    assert fake_hub.pings == pings
    assert avail == []


async def test_stop_during_the_back_off_cancels_the_retry(fake_hub: FakeHub, start_hub: StartFn, fast: None) -> None:
    hub = await start_hub()
    avail = watch_availability(hub)
    await fake_hub.drop_clients()
    await until(lambda: avail == [False])
    await hub.async_stop()
    await asyncio.sleep(0.2)
    assert avail == [False]
    assert fake_hub.client_count == 0


async def test_a_push_during_stop_is_not_handled(
    session: aiohttp.ClientSession, fake_hub: FakeHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The push listener goes first: nothing a late frame says starts a listener call or a device.get after stop."""
    client = HubClient(session, fake_hub.host, fake_hub.port)
    hub = ZhacHub(lambda: client)
    await hub.async_start()
    devs = watch_devices(hub)
    fake_hub.devices[IEEE_C] = device_row(IEEE_C)
    close = client.close

    async def push_then_close() -> None:  # the client is closed last: a frame can still arrive until then
        await fake_hub.push("device.added", {"ieee": IEEE_C, "friendly": "x", "name": "x"})
        await asyncio.sleep(0.1)
        await close()

    monkeypatch.setattr(client, "close", push_then_close)
    await hub.async_stop()
    assert devs == []
    assert HEX_C not in hub.devices
