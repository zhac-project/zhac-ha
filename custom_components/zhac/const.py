# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Constants of the ZHAC integration."""

DOMAIN = "zhac"
DEFAULT_PORT = 80
WS_PATH = "/ws"
STATUS_PATH = "/api/status"  # public REST: what the sign-in page needs (auth_enabled, pair_button)
PAIR_PATH = "/api/auth/pair"  # public REST: POST asks, GET <request_id> collects the token (hub: auth.cpp)
SUPPORTED_API_MAJOR = 1  # the hub API major this integration speaks (zhac-wired-core docs/API_CONTRACT.md)

KEEPALIVE_S = 30
REQUEST_TIMEOUT_S = 10
RECONNECT_MIN_S = 1
RECONNECT_MAX_S = 60
# A token refused on reconnect is tried once more after this: the hub locks a peer out for 5 refusals in 60 s
# (auth.cpp), which failures of others from Home Assistant's address can cause; a wrong token is refused again.
AUTH_RETRY_S = 65

EVENT_ACTION = "zhac_action"
CONF_TOKEN = "token"

PLATFORMS: list[str] = [
    "binary_sensor",
    "button",
    "climate",
    "cover",
    "event",
    "fan",
    "light",
    "lock",
    "number",
    "select",
    "sensor",
    "switch",
    "text",
]
