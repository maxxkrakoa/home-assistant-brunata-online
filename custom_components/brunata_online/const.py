"""Constants for the Home Assistant Brunata Online integration."""

from datetime import timedelta
import logging

DOMAIN = "brunata_online"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"

LOGGER = logging.getLogger(__package__)

# Adaptive polling intervals
POLL_INTERVAL_FAST = timedelta(minutes=30)
POLL_INTERVAL_NORMAL = timedelta(hours=6)

# Expected daily publish window in local time (water ~01:00, electricity ~02:42)
PUBLISH_WINDOW_START_HOUR = 0
PUBLISH_WINDOW_START_MINUTE = 30
PUBLISH_WINDOW_END_HOUR = 5

# Consumption history window for exact-day statistics import
BACKFILL_DAYS_INITIAL = 90
BACKFILL_DAYS_REFRESH = 14
