"""Read departures from an existing MPK stop without triggering a refresh."""

from dataclasses import replace
from datetime import datetime, time, timedelta

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .configuration import configured_boards
from .const import DOMAIN, WARSAW
from .realtime import Board, departures_by_board
from .schedule import normalize

SCHEMA = vol.Schema(
    {
        vol.Exclusive("entity_id", "location"): cv.entity_id,
        vol.Exclusive("stop", "location"): cv.string,
        vol.Optional("direction"): cv.string,
        vol.Required("date"): cv.date,
        vol.Optional("start_time", default="00:00:00"): cv.time,
        vol.Optional("end_time"): cv.time,
        vol.Optional("line"): vol.All(cv.string, str.strip),
    }
)


def select_stop(schedule, catalog, boards, line, stop, direction):
    """Prefer explicit line assignments, then check actual boarding opportunities."""
    lines = frozenset([line]) if line else frozenset()
    directions = (direction,) if direction else ()
    preferred = [b for b in boards if line in b.lines]
    if stop:
        exact = [s.id for s in catalog.values() if (s.code or s.id) == stop]
        key = normalize(stop)
        names = (
            {s.id: normalize(s.name) for s in catalog.values()}
            if key and not exact
            else {}
        )
        ids = (
            exact
            or [i for i, n in names.items() if n == key]
            or [i for i, n in names.items() if key in n]
        )
    else:
        selected = preferred or boards
        ids = list(dict.fromkeys(b.stop_id for b in selected))
        if preferred and len(ids) == 1 and not direction:
            filters = (
                ()
                if any(not b.directions for b in preferred)
                else tuple(d for b in preferred for d in b.directions)
            )
            return Board("query", ids[0], lines, filters)
    if (
        (len(ids) > 1 or (not stop and not preferred))
        and (line or direction)
        and len(ids) <= 50
    ):
        with schedule.reader() as reader:
            ids = [
                i
                for i in ids
                if any(
                    Board("query", i, lines, directions).matches(v)
                    for v in reader.boarding_visits(i)
                )
            ]
    if len(ids) != 1:
        return {
            "status": "choose_stop" if ids else "specify_stop",
            "stops": [catalog[i].label for i in ids[:10]],
            "list": [],
        }
    return Board("query", ids[0], lines, directions)


@callback
def register_actions(hass: HomeAssistant) -> None:
    """Expose a response-only timetable lookup."""

    async def get_departures(call: ServiceCall) -> dict:
        data = call.data
        entity = None
        if "entity_id" in data:
            entity = er.async_get(hass).async_get(data["entity_id"])
            if not entity or entity.platform != DOMAIN or not entity.config_entry_id:
                raise ServiceValidationError("Select an MPK Łódź stop sensor")
            entry = hass.config_entries.async_get_entry(entity.config_entry_id)
        else:
            entry = next(
                (
                    e
                    for e in hass.config_entries.async_entries(DOMAIN)
                    if e.state is ConfigEntryState.LOADED
                ),
                None,
            )
        if not entry or entry.state is not ConfigEntryState.LOADED:
            raise ServiceValidationError("MPK Łódź is unavailable")
        coordinator = entry.runtime_data
        catalog = coordinator.catalog
        boards = configured_boards(entry, catalog)
        line = data.get("line", "").casefold()
        direction = normalize(data.get("direction", ""))
        if entity:
            board = next((b for b in boards if b.id == entity.config_subentry_id), None)
            if not board:
                raise ServiceValidationError("Stop missing from the current timetable")
            board = replace(board, extra_direction=direction)
        else:
            board = await hass.async_add_executor_job(
                select_stop,
                coordinator.schedule,
                catalog,
                boards,
                line,
                data.get("stop", "").strip(),
                direction,
            )
            if isinstance(board, dict):
                return board

        day = data["date"]
        start = datetime.combine(day, data["start_time"], WARSAW)
        end = (
            datetime.combine(day, data["end_time"], WARSAW)
            if "end_time" in data
            else datetime.combine(day + timedelta(days=1), time.min, WARSAW)
        )
        if end <= start:
            raise ServiceValidationError("end_time must be later than start_time")
        now = datetime.now(WARSAW)
        stop_name = catalog[board.stop_id].name
        rows = []
        if end > now:
            results = await hass.async_add_executor_job(
                departures_by_board,
                coordinator.schedule,
                (board,),
                max(start, now),
                coordinator.current_feed if day == now.date() else None,
            )
            for item in results[board.id]:
                if item.timestamp >= end.timestamp():
                    break
                if line and item.line.casefold() != line:
                    continue
                rows.append(
                    {
                        "line": item.line,
                        "direction": item.direction,
                        "departure": datetime.fromtimestamp(
                            item.timestamp, WARSAW
                        ).strftime("%H:%M"),
                        "departure_ts": item.timestamp,
                        "realtime": int(item.realtime),
                    }
                )
        return {
            "status": "ok" if rows else "no_data",
            "stop_name": stop_name,
            "date": day.isoformat(),
            "list": rows,
        }

    hass.services.async_register(
        DOMAIN,
        "get_departures",
        get_departures,
        schema=SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
