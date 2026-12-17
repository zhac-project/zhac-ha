# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: the fake hub, on a free local port."""

from collections.abc import AsyncIterator

import aiohttp
import pytest
from fake_hub import FakeHub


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
