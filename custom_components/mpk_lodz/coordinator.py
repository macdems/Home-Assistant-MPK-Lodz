"""Fetch one complete MPK Łódź realtime snapshot per poll."""

import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from time import time
from zipfile import BadZipFile

from aiohttp import ClientError, ClientTimeout
from google.protobuf.message import DecodeError
from google.transit.gtfs_realtime_pb2 import FeedMessage
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .configuration import configured_boards
from .const import (
    CONF_REALTIME_INTERVAL,
    DEFAULT_REALTIME_INTERVAL,
    DISPLAY_INTERVAL,
    DOMAIN,
    GTFS_URL,
    TRIP_UPDATES_URL,
)
from .realtime import Board, Departure, decode_snapshot, departures_by_board
from .schedule import Schedule, Stop

_LOGGER = logging.getLogger(__name__)
STATIC_INTERVAL = 24 * 3600
STATIC_RETRY = 15 * 60


class MpkCoordinator(DataUpdateCoordinator[dict[str, tuple[Departure, ...]]]):
    """Share one schedule and one realtime poll across all stop sensors."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=DISPLAY_INTERVAL,
        )
        self.schedule = Schedule(
            Path(hass.config.path(".storage", "mpk_lodz_gtfs.sqlite"))
        )
        self.catalog: dict[str, Stop] = {}
        self._boards: tuple[Board, ...] = ()
        self._feed: FeedMessage | None = None
        self._realtime_ok = True
        self._interval = entry.options.get(
            CONF_REALTIME_INTERVAL, DEFAULT_REALTIME_INTERVAL
        )
        self._next_realtime_fetch = 0
        self._session = async_get_clientsession(hass)
        self._next_archive_check = 0.0
        self._archive_task = None

    @property
    def current_feed(self) -> FeedMessage | None:
        """Share the last snapshot with on-demand queries."""
        return self._feed

    async def _async_setup(self) -> None:
        metadata = await self.hass.async_add_executor_job(self.schedule.metadata)
        if metadata is None:
            await self._async_fetch_archive({})
        else:
            modified = await self.hass.async_add_executor_job(self.schedule.path.stat)
            self._next_archive_check = modified.st_mtime + STATIC_INTERVAL
        self.catalog = await self.hass.async_add_executor_job(self.schedule.stops)
        self._boards = configured_boards(self.config_entry, self.catalog)

    async def _async_fetch_archive(self, metadata: dict[str, str]) -> None:
        headers = {}
        if etag := metadata.get("ETag"):
            headers["If-None-Match"] = etag
        if modified := metadata.get("Last-Modified"):
            headers["If-Modified-Since"] = modified

        try:
            async with self._session.get(
                GTFS_URL, headers=headers, timeout=ClientTimeout(total=180)
            ) as response:
                if response.status == 304:
                    await self.hass.async_add_executor_job(self.schedule.path.touch)
                else:
                    response.raise_for_status()
                    payload = await response.read()
                    validators = {
                        name: response.headers[name]
                        for name in ("ETag", "Last-Modified")
                        if name in response.headers
                    }
                    await self.hass.async_add_executor_job(
                        self.schedule.import_archive, payload, validators
                    )
        except (
            ClientError,
            TimeoutError,
            OSError,
            BadZipFile,
            sqlite3.Error,
            KeyError,
            ValueError,
        ) as err:
            raise UpdateFailed(f"Nie udało się odczytać GTFS: {err}") from err
        self._next_archive_check = time() + STATIC_INTERVAL

    async def _async_check_archive(self) -> None:
        try:
            metadata = await self.hass.async_add_executor_job(self.schedule.metadata)
            await self._async_fetch_archive(metadata or {})
            self.catalog = await self.hass.async_add_executor_job(self.schedule.stops)
            self._boards = configured_boards(self.config_entry, self.catalog)
        except (UpdateFailed, sqlite3.Error) as err:
            self._next_archive_check = time() + STATIC_RETRY
            _LOGGER.warning("Zachowuję dotychczasowe dane GTFS: %s", err)

    async def _async_fetch_realtime(self) -> None:
        try:
            async with self._session.get(
                TRIP_UPDATES_URL, timeout=ClientTimeout(total=10)
            ) as response:
                response.raise_for_status()
                payload = await response.read()
            self._feed = decode_snapshot(payload, datetime.now(UTC))
        except (ClientError, TimeoutError, DecodeError, ValueError) as err:
            self._feed = None
            if self._realtime_ok:
                _LOGGER.warning("GTFS-RT niedostępny, używam rozkładu GTFS: %s", err)
            self._realtime_ok = False
        else:
            if not self._realtime_ok:
                _LOGGER.info("Wznowiono korzystanie z GTFS-RT")
            self._realtime_ok = True

    async def _async_update_data(self) -> dict[str, tuple[Departure, ...]]:
        if not self.config_entry.subentries:
            return {}
        if time() >= self._next_archive_check and (
            self._archive_task is None or self._archive_task.done()
        ):
            self._archive_task = self.config_entry.async_create_background_task(
                self.hass, self._async_check_archive(), "mpk_lodz_refresh_gtfs"
            )

        # Use the same whole-second resolution as the coordinator timer.
        tick = int(self.hass.loop.time())
        if self._boards and tick >= self._next_realtime_fetch:
            self._next_realtime_fetch = tick + self._interval
            await self._async_fetch_realtime()
        try:
            return await self.hass.async_add_executor_job(
                departures_by_board,
                self.schedule,
                self._boards,
                datetime.now(UTC),
                self._feed,
            )
        except (sqlite3.Error, ValueError, OverflowError) as err:
            raise UpdateFailed(f"Nie udało się przygotować odjazdów: {err}") from err
