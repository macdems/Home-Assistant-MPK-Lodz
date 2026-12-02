"""Add the service and select stop boards from the GTFS catalog."""

import json

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .configuration import (
    CONF_LEGACY_DEVICE_ID,
    CONF_LEGACY_ENTITY_ID,
    board_filters,
    configured_stop_id,
    legacy_identifiers,
)
from .const import (
    CONF_DIRECTIONS,
    CONF_LEGACY_ID,
    CONF_LEGACY_NUMBER,
    CONF_LINES,
    CONF_REALTIME_INTERVAL,
    CONF_STOP_ID,
    DEFAULT_NAME,
    DEFAULT_REALTIME_INTERVAL,
    DOMAIN,
    REALTIME_INTERVALS,
    SUBENTRY_STOP,
)
from .realtime import split_filter
from .schedule import Stop, normalize

CONF_QUERY = "query"
MAX_MATCHES = 50


class MpkLodzConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Allow one instance so every board shares the same poll."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if user_input is not None:
            title = user_input[CONF_NAME] or DEFAULT_NAME
            return self.async_create_entry(title=title, data={CONF_NAME: title})
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {vol.Required(CONF_NAME, default=DEFAULT_NAME): str}
            ),
        )

    @classmethod
    @callback
    def async_get_supported_subentry_types(cls, config_entry):
        return {SUBENTRY_STOP: MpkStopFlow}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return MpkOptionsFlow()


class MpkOptionsFlow(config_entries.OptionsFlow):
    """Configure the network polling rate for all stop boards."""

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_REALTIME_INTERVAL: int(user_input[CONF_REALTIME_INTERVAL])}
            )
        current = self.config_entry.options.get(
            CONF_REALTIME_INTERVAL, DEFAULT_REALTIME_INTERVAL
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_REALTIME_INTERVAL, default=str(current)
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[str(seconds) for seconds in REALTIME_INTERVALS],
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )


def _find_stops(query: str, catalog: dict[str, Stop]) -> list[Stop]:
    query = query.strip().casefold()
    if not query:
        return []
    exact = [
        stop
        for stop in catalog.values()
        if query in (stop.id.casefold(), stop.code.casefold())
    ]
    if exact:
        return sorted(exact, key=lambda stop: stop.label)
    words = normalize(query).split()
    if not words:
        return []
    return sorted(
        (
            stop
            for stop in catalog.values()
            if all(word in normalize(stop.label) for word in words)
        ),
        key=lambda stop: (normalize(stop.name), stop.code, stop.id),
    )


class MpkStopFlow(config_entries.ConfigSubentryFlow):
    """Add or reconfigure a stop and its filters."""

    _matches: list[Stop]

    async def async_step_user(self, user_input=None):
        return await self._async_search("user", user_input)

    async def async_step_reconfigure(self, user_input=None):
        return await self._async_search("reconfigure", user_input)

    async def _async_search(self, step: str, user_input):
        entry = self._get_entry()
        if not hasattr(entry, "runtime_data"):
            return self.async_abort(reason="not_ready")
        catalog = entry.runtime_data.catalog
        existing = (
            self._get_reconfigure_subentry().data if step == "reconfigure" else {}
        )
        errors = {}
        if user_input is not None:
            query = user_input[CONF_QUERY]
            self._matches = _find_stops(query, catalog)
            if 0 < len(self._matches) <= MAX_MATCHES:
                return await self.async_step_stop()
            errors[CONF_QUERY] = "too_many_stops" if self._matches else "no_stops"
        else:
            query = str(
                configured_stop_id(existing, catalog)
                or existing.get(CONF_LEGACY_ID)
                or existing.get(CONF_LEGACY_NUMBER)
                or ""
            )
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema(
                {vol.Required(CONF_QUERY, description={"suggested_value": query}): str}
            ),
            errors=errors,
        )

    async def async_step_stop(self, user_input=None):
        entry = self._get_entry()
        catalog = entry.runtime_data.catalog
        subentry = (
            self._get_reconfigure_subentry() if self.source == "reconfigure" else None
        )
        existing = subentry.data if subentry else {}
        errors = {}
        if user_input is not None:
            data = {
                CONF_STOP_ID: user_input[CONF_STOP_ID],
                CONF_NAME: user_input.get(CONF_NAME, "").strip(),
                CONF_LINES: ", ".join(split_filter(user_input.get(CONF_LINES, ""))),
                CONF_DIRECTIONS: ", ".join(
                    split_filter(user_input.get(CONF_DIRECTIONS, ""))
                ),
            }
            stop = catalog.get(data[CONF_STOP_ID])
            lines, directions = board_filters(data)
            if stop is None:
                return self.async_abort(reason="stop_changed")
            if any(
                other is not subentry
                and other.subentry_type == SUBENTRY_STOP
                and (
                    configured_stop_id(other.data, catalog),
                    *board_filters(other.data),
                )
                == (stop.id, lines, directions)
                for other in entry.subentries.values()
            ):
                errors["base"] = "duplicate_stop"
                existing = data
            else:
                title = data[CONF_NAME] or stop.label
                if data[CONF_LINES]:
                    title += f" · {data[CONF_LINES]}"
                if data[CONF_DIRECTIONS]:
                    title += f" → {data[CONF_DIRECTIONS]}"
                unique_id = json.dumps(
                    [stop.id, sorted(lines), directions], ensure_ascii=False
                )
                if subentry is None:
                    return self.async_create_entry(
                        title=title, data=data, unique_id=unique_id
                    )
                if legacy := legacy_identifiers(entry, subentry):
                    data[CONF_LEGACY_ENTITY_ID], data[CONF_LEGACY_DEVICE_ID] = legacy
                return self.async_update_and_abort(
                    entry, subentry, title=title, data=data, unique_id=unique_id
                )

        options = [
            SelectOptionDict(value=stop.id, label=stop.label) for stop in self._matches
        ]
        suggested = configured_stop_id(existing, catalog)
        if len(options) == 1:
            suggested = options[0]["value"]
        return self.async_show_form(
            step_id="stop",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_STOP_ID, description={"suggested_value": suggested}
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=options, mode=SelectSelectorMode.DROPDOWN
                        )
                    ),
                    vol.Optional(
                        CONF_NAME,
                        description={"suggested_value": existing.get(CONF_NAME, "")},
                    ): str,
                    vol.Optional(
                        CONF_LINES,
                        description={"suggested_value": existing.get(CONF_LINES, "")},
                    ): str,
                    vol.Optional(
                        CONF_DIRECTIONS,
                        description={
                            "suggested_value": existing.get(CONF_DIRECTIONS, "")
                        },
                    ): str,
                }
            ),
            errors=errors,
        )
