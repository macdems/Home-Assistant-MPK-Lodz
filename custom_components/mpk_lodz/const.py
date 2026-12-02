"""MPK Łódź integration constants."""

from datetime import timedelta
from zoneinfo import ZoneInfo

DOMAIN = "mpk_lodz"
DEFAULT_NAME = "MPK Łódź"
SUBENTRY_STOP = "stop"
CONF_STOP_ID = "stop_id"
CONF_LEGACY_ID = "id"
CONF_LEGACY_NUMBER = "num"
CONF_LINES = "lines"
CONF_DIRECTIONS = "directions"
CONF_REALTIME_INTERVAL = "realtime_interval"

WARSAW = ZoneInfo("Europe/Warsaw")
GTFS_BASE_URL = "https://otwarte.miasto.lodz.pl/wp-content/uploads/2025/06"
GTFS_URL = f"{GTFS_BASE_URL}/GTFS.zip"
TRIP_UPDATES_URL = f"{GTFS_BASE_URL}/trip_updates.bin"
DISPLAY_INTERVAL = timedelta(seconds=15)
DEFAULT_REALTIME_INTERVAL = 30
REALTIME_INTERVALS = (15, 30, 45, 60, 90, 120, 180, 300, 600)
MAX_FEED_AGE = timedelta(minutes=5)
MAX_DEPARTURES = 5
