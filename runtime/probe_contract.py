"""Shared timing bounds for the startup uBlock behavior probe."""

from __future__ import annotations

import math


PROBE_RETRY_HORIZON_SECONDS = 105.0
READINESS_TIMEOUT_SECONDS = 110.0
# The firewall lease starts before navigation; the worker deadline starts only
# after navigation reaches the probe page. _navigate_firefox may spend up to
# 35 seconds in its bounded xdotool calls, so retain 20 seconds of lease slack.
FIREFOX_NAVIGATION_MAX_SECONDS = 35
PROBE_WINDOW_SAFETY_SECONDS = 20
PROBE_WINDOW_TIMEOUT_SECONDS = int(
    READINESS_TIMEOUT_SECONDS + FIREFOX_NAVIGATION_MAX_SECONDS + PROBE_WINDOW_SAFETY_SECONDS
)
# Covers startup, both probe navigations, and bounded cleanup after rejection.
WORKER_RPC_TIMEOUT_SECONDS = 290.0
WORKER_HEALTH_SOCKET_SUFFIX = ".health"
WORKER_HEALTH_TIMEOUT_SECONDS = 1.5
PROBE_RETRY_INTERVAL_SECONDS = 0.25
PROBE_RETRY_INTERVAL_MILLISECONDS = int(PROBE_RETRY_INTERVAL_SECONDS * 1000)
MAX_TRACKER_ATTEMPTS = math.ceil(PROBE_RETRY_HORIZON_SECONDS / PROBE_RETRY_INTERVAL_SECONDS)
