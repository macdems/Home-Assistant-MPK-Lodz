"""Expose each stop's matching departures as JSON-compatible data."""

from datetime import UTC, datetime

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MpkConfigEntry
from .configuration import configured_stop_id, legacy_identifiers
from .const import DEFAULT_NAME, DOMAIN, SUBENTRY_STOP, WARSAW
from .coordinator import MpkCoordinator


async def async_setup_entry(
    hass: HomeAssistant, entry: MpkConfigEntry, async_add_entities
) -> None:
    """Create one sensor per stop configuration."""
    for subentry in entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_STOP:
            async_add_entities(
                [MpkDeparturesSensor(entry, subentry)],
                config_subentry_id=subentry.subentry_id,
            )


class MpkDeparturesSensor(CoordinatorEntity[MpkCoordinator], SensorEntity):
    """Show the next departure and list departures for each matching line."""

    _attr_icon = "mdi:bus-clock"
    _attr_has_entity_name = True
    _attr_translation_key = "departures"
    _unrecorded_attributes = frozenset({"list"})

    def __init__(self, entry: MpkConfigEntry, subentry: ConfigSubentry) -> None:
        super().__init__(entry.runtime_data)
        self._board_id = subentry.subentry_id
        self._stop_data = subentry.data
        integration_name = entry.data.get(CONF_NAME, DEFAULT_NAME)
        self._attr_unique_id, device_id = legacy_identifiers(entry, subentry) or (
            subentry.subentry_id,
            subentry.subentry_id,
        )
        self._attr_device_info = DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, device_id)},
            name=f"{integration_name} – {subentry.title}",
        )
        self._update_departures()

    @property
    def available(self) -> bool:
        """Show unresolved stops as unavailable."""
        return super().available and self._board_id in self.coordinator.data

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update_departures()
        super()._handle_coordinator_update()

    @callback
    def _update_departures(self) -> None:
        now = datetime.now(UTC).timestamp()
        rows = []
        for departure in self.coordinator.data.get(self._board_id, ()):
            if departure.timestamp < now:
                continue
            seconds = int(departure.timestamp - now)
            rows.append(
                {
                    "line": departure.line,
                    "direction": departure.direction,
                    "departure": datetime.fromtimestamp(
                        departure.timestamp, WARSAW
                    ).strftime("%H:%M"),
                    "departure_ts": departure.timestamp,
                    "time_to_departure": seconds // 60,
                    "seconds_to_departure": seconds,
                    "realtime": int(departure.realtime),
                }
            )
        self._attr_native_value = None
        if rows:
            next_departure = rows[0]
            self._attr_native_value = (
                f"{next_departure['line']}, kier. {next_departure['direction']}: "
                f"{next_departure['departure']} ({next_departure['time_to_departure']}m)"
            )
        catalog = self.coordinator.catalog
        stop_id = configured_stop_id(self._stop_data, catalog)
        self._attr_extra_state_attributes = {
            "list": rows,
            "stop_name": catalog[stop_id].name if stop_id is not None else None,
        }
