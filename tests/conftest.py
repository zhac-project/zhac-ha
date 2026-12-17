# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: the fake hub, on a free local port, and a config entry that points at it."""

from collections.abc import AsyncIterator, Awaitable, Callable

import aiohttp
import pytest
from fake_hub import HUB_MAC, OTHER_MAC, FakeHub
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.zhac import hub as hub_module
from custom_components.zhac.const import CONF_TOKEN, DOMAIN


@pytest.fixture
async def fake_hub(socket_enabled: None, unused_tcp_port: int) -> AsyncIterator[FakeHub]:
    """A running FakeHub, sign-in off. The plugin blocks sockets; `socket_enabled` lets the local ones through."""
    hub = FakeHub(unused_tcp_port)
    await hub.start()
    yield hub
    await hub.stop()


@pytest.fixture
async def session(socket_enabled: None) -> AsyncIterator[aiohttp.ClientSession]:
    async with aiohttp.ClientSession() as client_session:
        yield client_session


@pytest.fixture
def fast_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Back-off, and the wait before a refused token is tried again, in milliseconds."""
    monkeypatch.setattr(hub_module, "RECONNECT_MIN_S", 0.01)
    monkeypatch.setattr(hub_module, "RECONNECT_MAX_S", 0.04)
    monkeypatch.setattr(hub_module, "AUTH_RETRY_S", 0.05)


@pytest.fixture
def config_entry(fake_hub: FakeHub) -> MockConfigEntry:
    """An entry for the fake hub. Not added to Home Assistant yet."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="zhac-test",
        unique_id=HUB_MAC,
        data={CONF_HOST: fake_hub.host, CONF_PORT: fake_hub.port, CONF_TOKEN: ""},
    )


@pytest.fixture
async def other_hub(
    hass: HomeAssistant, socket_enabled: None, unused_tcp_port_factory: Callable[[], int]
) -> AsyncIterator[tuple[FakeHub, MockConfigEntry]]:
    """A second running FakeHub (MAC OTHER_MAC, sign-in off) and an entry for it, not added yet; unloaded at the end."""
    hub = FakeHub(unused_tcp_port_factory())
    hub.net_status_data["mac"] = OTHER_MAC
    await hub.start()
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="other",
        unique_id=OTHER_MAC,
        data={CONF_HOST: hub.host, CONF_PORT: hub.port, CONF_TOKEN: ""},
    )
    yield hub, entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)
    await hub.stop()


@pytest.fixture
def setup_entry(hass: HomeAssistant) -> Callable[[MockConfigEntry], Awaitable[None]]:
    """setup_entry(entry) adds the entry (unless the test did) and sets it up; the entry's state tells how it went."""

    async def _setup(entry: MockConfigEntry) -> None:
        if hass.config_entries.async_get_entry(entry.entry_id) is None:
            entry.add_to_hass(hass)
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    return _setup


@pytest.fixture
async def unload_entries(hass: HomeAssistant, fake_hub: FakeHub) -> AsyncIterator[None]:
    """Unload what a test left loaded, while the fake hub still runs: no hub is left to find it gone."""
    yield
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)
