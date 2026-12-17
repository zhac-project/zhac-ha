# SPDX-FileCopyrightText: 2026 Evgenij Cjura and project contributors
# SPDX-License-Identifier: Apache-2.0
"""Constants of the ZHAC integration."""

DOMAIN = "zhac"
DEFAULT_PORT = 80
WS_PATH = "/ws"

KEEPALIVE_S = 30
REQUEST_TIMEOUT_S = 10
RECONNECT_MIN_S = 1
RECONNECT_MAX_S = 60

EVENT_ACTION = "zhac_action"
CONF_TOKEN = "token"

PLATFORMS: list[str] = [
    "binary_sensor",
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
