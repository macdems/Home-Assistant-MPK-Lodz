"""MPK Łódź departures from the city's GTFS feeds."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .coordinator import MpkCoordinator
from .services import register_actions

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.SENSOR]
type MpkConfigEntry = ConfigEntry[MpkCoordinator]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register actions once, independently of entry reloads."""
    register_actions(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MpkConfigEntry) -> bool:
    """Set up one coordinator for every configured stop."""
    coordinator = MpkCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: MpkConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: MpkConfigEntry) -> bool:
    """Unload the sensors and their shared coordinator."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
