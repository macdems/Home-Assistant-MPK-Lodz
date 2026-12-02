"""Match stored stop configurations to the city catalog."""

from collections.abc import Mapping

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_NAME
from homeassistant.util import slugify

from .const import (
    CONF_DIRECTIONS,
    CONF_LEGACY_ID,
    CONF_LEGACY_NUMBER,
    CONF_LINES,
    CONF_STOP_ID,
    DEFAULT_NAME,
    SUBENTRY_STOP,
)
from .realtime import Board, split_filter
from .schedule import Stop, normalize

CONF_LEGACY_ENTITY_ID = "legacy_entity_unique_id"
CONF_LEGACY_DEVICE_ID = "legacy_device_identifier"


def configured_stop_id(data: Mapping, catalog: dict[str, Stop]) -> str | None:
    """Resolve the current GTFS stop ID or the old ITS stop ID or number."""
    if stop_id := data.get(CONF_STOP_ID) or data.get(CONF_LEGACY_ID):
        value = str(stop_id)
        return value if value in catalog else None
    if number := data.get(CONF_LEGACY_NUMBER):
        code = str(number).lstrip("0")
        matches = [
            stop.id
            for stop in catalog.values()
            if stop.code and stop.code.lstrip("0") == code
        ]
        if len(matches) == 1:
            return matches[0]
    return None


def board_filters(data: Mapping) -> tuple[frozenset[str], tuple[str, ...]]:
    """Normalize filters for matching and detecting duplicate boards."""
    lines = frozenset(
        value.casefold() for value in split_filter(data.get(CONF_LINES, ""))
    )
    directions = tuple(
        sorted(
            {
                key
                for value in split_filter(data.get(CONF_DIRECTIONS, ""))
                if (key := normalize(value))
            }
        )
    )
    return lines, directions


def configured_boards(
    entry: ConfigEntry, catalog: dict[str, Stop]
) -> tuple[Board, ...]:
    """Use one selection per valid stop subentry."""
    return tuple(
        Board(subentry.subentry_id, stop_id, *board_filters(subentry.data))
        for subentry in entry.subentries.values()
        if subentry.subentry_type == SUBENTRY_STOP
        and (stop_id := configured_stop_id(subentry.data, catalog))
    )


def legacy_identifiers(
    entry: ConfigEntry, subentry: ConfigSubentry
) -> tuple[str, str] | None:
    """Preserve old registry identifiers when replacing the previous component."""
    data = subentry.data
    if device_id := data.get(CONF_LEGACY_DEVICE_ID):
        return data[CONF_LEGACY_ENTITY_ID], device_id

    old_id = data.get(CONF_LEGACY_ID)
    old_number = data.get(CONF_LEGACY_NUMBER)
    if not (old_id or old_number):
        return None
    integration_name = entry.data.get(CONF_NAME, DEFAULT_NAME)
    old_stop = str(old_id) if old_id else f"num{old_number}"
    device_id = slugify(f"{integration_name} {old_stop}")
    lines = ",".join(split_filter(data.get(CONF_LINES, "")))
    directions = ",".join(split_filter(data.get(CONF_DIRECTIONS, "")))
    return f"{device_id}_{lines}_{directions}", device_id
