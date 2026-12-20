"""Regression tests for the Łódź feed and Home Assistant setup."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
import json
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pytest
import yaml
from homeassistant.setup import async_setup_component
from aiohttp import ClientConnectionError
from google.transit import gtfs_realtime_pb2 as gtfs
from homeassistant import bootstrap, config_entries, loader
from homeassistant.const import CONF_NAME, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.mpk_lodz.const import (
    CONF_REALTIME_INTERVAL,
    DOMAIN,
    GTFS_URL,
    TRIP_UPDATES_URL,
)
from custom_components.mpk_lodz.realtime import (
    Board,
    Departure,
    decode_snapshot,
    departures_by_board,
)
from custom_components.mpk_lodz.schedule import Schedule, service_origin

DAY = date(2026, 12, 4)
ORIGIN = service_origin(DAY)
NOW = datetime.fromtimestamp(ORIGIN + 12 * 3600, UTC)


@pytest.fixture
def archive_bytes():
    trips = ["route_id,service_id,trip_id,trip_headsign"]
    visits = ["trip_id,stop_sequence,stop_id,arrival_time,departure_time,pickup_type"]
    for line in ("10A", "N3"):
        for number in range(1, 8):
            trip_id = f"{line}-{number}"
            hour = 24 if line == "N3" else 12
            minute = 2 * number
            headsign = "Łódź Fabryczna" if number % 2 else "Retkinia"
            trips.append(f"{line},F,{trip_id},{headsign}")
            visits.extend(
                (
                    f"{trip_id},1,A,{hour:02}:{minute - 1:02}:00,{hour:02}:{minute - 1:02}:00,0",
                    f"{trip_id},2,B,{hour:02}:{minute:02}:00,{hour:02}:{minute:02}:20,0",
                    f"{trip_id},3,C,{hour:02}:{minute + 1:02}:00,{hour:02}:{minute + 1:02}:00,0",
                )
            )
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr(
            "stops.txt",
            "stop_id,stop_code,stop_name\nA,0001,Gdańska\nB,0002,Łódź Fabryczna\nC,0003,Koniec\n",
        )
        archive.writestr("routes.txt", "route_id,route_short_name\n10A,10A\nN3,N3\n")
        archive.writestr("trips.txt", "\n".join(trips))
        archive.writestr("stop_times.txt", "\n".join(visits))
        archive.writestr(
            "calendar.txt",
            "service_id,start_date,end_date,monday,tuesday,wednesday,thursday,friday,saturday,sunday\nF,20261204,20261219,0,0,0,0,1,0,0\n",
        )
        archive.writestr(
            "calendar_dates.txt",
            "service_id,date,exception_type\nF,20261211,2\nF,20261212,1\n",
        )
    return data.getvalue()


@pytest.fixture
def schedule(tmp_path, archive_bytes):
    schedule = Schedule(tmp_path / "schedule.sqlite")
    schedule.import_archive(archive_bytes, {"ETag": '"v1"'})
    return schedule


def _feed(now=NOW):
    feed = gtfs.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = int(now.timestamp())
    return feed


def _trip(feed, trip_id):
    entity = feed.entity.add(id=trip_id)
    update = entity.trip_update
    update.trip.trip_id = trip_id
    return update


def test_five_per_line_with_live_and_scheduled_departures(schedule):
    feed = _feed()
    late = _trip(feed, "10A-1").stop_time_update.add(stop_sequence=1)
    late.arrival.delay = 240  # Propagates to B.
    cancelled = _trip(feed, "10A-2")
    cancelled.trip.schedule_relationship = gtfs.TripDescriptor.CANCELED
    skipped = _trip(feed, "10A-3").stop_time_update.add(stop_sequence=2)
    skipped.schedule_relationship = gtfs.TripUpdate.StopTimeUpdate.SKIPPED
    no_data = _trip(feed, "10A-4")
    no_data.delay = 90
    no_data.stop_time_update.add(
        stop_sequence=2, schedule_relationship=gtfs.TripUpdate.StopTimeUpdate.NO_DATA
    )
    at_stop = _trip(feed, "10A-5").stop_time_update.add(stop_id="B")
    at_stop.arrival.time = ORIGIN + 12 * 3600 + 420
    at_stop.arrival.delay = 60  # Absolute time takes precedence and dwell is added.
    on_time = _trip(feed, "10A-6").stop_time_update.add(stop_sequence=2)
    on_time.departure.delay = 0

    boards = (
        Board("both", "B", frozenset(), ()),
        Board("filtered", "B", frozenset({"10a"}), ("lodz fabryczna",)),
        Board("terminal", "C", frozenset(), ()),
    )
    result = departures_by_board(schedule, boards, NOW, feed)
    main = [item for item in result["both"] if item.line == "10A"]
    assert Counter(entry.line for entry in result["both"]) == {"10A": 5, "N3": 5}
    assert [item.trip_id for item in main] == [
        "10A-1",
        "10A-5",
        "10A-4",
        "10A-6",
        "10A-7",
    ]
    assert [item.delay for item in main] == [240, -180, None, 0, None]
    assert main[0].as_dict()["scheduled_departure"] == "12:02"
    assert main[1].as_dict()["scheduled_departure"] == "12:10"
    assert [item.realtime for item in main] == [True, True, False, True, False]
    assert [item.timestamp - int(NOW.timestamp()) for item in main] == [
        380,
        440,
        500,
        740,
        860,
    ]
    assert len(result["filtered"]) == 5
    assert all(item.direction == "Łódź Fabryczna" for item in result["filtered"])
    assert result["terminal"] == ()


def test_service_day_after_midnight_and_calendar_exception(schedule):
    now = datetime.fromtimestamp(ORIGIN + 24 * 3600, UTC)
    feed = _feed(now)
    update = _trip(feed, "N3-1").stop_time_update.add(stop_sequence=2)
    update.arrival.delay = 30
    board = Board("night", "B", frozenset({"n3"}), ())
    items = departures_by_board(schedule, (board,), now, feed)["night"]
    assert items[0].timestamp == ORIGIN + 24 * 3600 + 170
    assert items[0].realtime
    now += timedelta(days=6)
    items = departures_by_board(schedule, (board,), now, None)["night"]
    assert items[0].timestamp == service_origin(date(2026, 12, 12)) + 24 * 3600 + 140
    assert not items[0].realtime


def test_stale_feed_is_rejected():
    with pytest.raises(ValueError, match="freshness"):
        decode_snapshot(_feed().SerializeToString(), NOW + timedelta(minutes=6))


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status
        self.headers = {"ETag": '"v1"'}
        self.read_count = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    def raise_for_status(self):
        pass

    async def read(self):
        self.read_count += 1
        return self.payload


@pytest.mark.asyncio
async def test_home_assistant_flow_shared_bin_and_cached_zip(tmp_path, archive_bytes):
    source = Path(__file__).resolve().parents[1]
    (tmp_path / "custom_components").symlink_to(
        source / "custom_components", target_is_directory=True
    )
    (tmp_path / ".storage").mkdir()
    hass = HomeAssistant(str(tmp_path))
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    await bootstrap.async_load_base_functionality(hass)
    archive = FakeResponse(archive_bytes)
    unchanged = FakeResponse(b"", status=304)
    requests = []
    offline = False

    class FakeSession:
        def get(self, url, **kwargs):
            requests.append((url, kwargs.get("headers")))
            if url == GTFS_URL:
                return unchanged if kwargs.get("headers") else archive
            assert url == TRIP_UPDATES_URL
            if offline:
                raise ClientConnectionError("offline")
            return FakeResponse(_feed(datetime.now(UTC)).SerializeToString())

    async def add_stop(entry_id, query, stop_id, lines):
        manager = hass.config_entries.subentries
        flow = await manager.async_init((entry_id, "stop"), context={"source": "user"})
        form = await manager.async_configure(flow["flow_id"], {"query": query})
        assert form["step_id"] == "stop"
        return await manager.async_configure(
            flow["flow_id"], {"stop_id": stop_id, "lines": lines}
        )

    try:
        with patch(
            "custom_components.mpk_lodz.coordinator.async_get_clientsession",
            return_value=FakeSession(),
        ):
            flow = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": "user"}
            )
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {CONF_NAME: "MPK Łódź"}
            )
            assert result["type"] == FlowResultType.CREATE_ENTRY
            entry = result["result"]
            assert entry.state is config_entries.ConfigEntryState.LOADED
            assert (await add_stop(entry.entry_id, "lodz fabryczna", "B", "10A"))[
                "type"
            ] == FlowResultType.CREATE_ENTRY
            await hass.async_block_till_done()
            assert (await add_stop(entry.entry_id, "0001", "A", "N3"))[
                "type"
            ] == FlowResultType.CREATE_ENTRY
            await hass.async_block_till_done()

            options = await hass.config_entries.options.async_init(entry.entry_id)
            await hass.config_entries.options.async_configure(
                options["flow_id"], {CONF_REALTIME_INTERVAL: "120"}
            )
            await hass.async_block_till_done()
            coordinator = entry.runtime_data
            assert coordinator._interval == 120
            assert len(coordinator.data) == 2

            requests.clear()
            coordinator._next_realtime_fetch = 0
            await coordinator.async_refresh()
            await coordinator.async_refresh()
            assert requests == [(TRIP_UPDATES_URL, None)]
            assert coordinator._feed is not None

            offline = True
            coordinator._next_realtime_fetch = 0
            await coordinator.async_refresh()
            assert coordinator.last_update_success
            assert coordinator._feed is None
            assert len(coordinator.data) == 2

            await coordinator._async_check_archive()
            assert requests[-1] == (GTFS_URL, {"If-None-Match": '"v1"'})
            assert archive.read_count == 1
            assert unchanged.read_count == 0
            sensors = hass.states.async_all("sensor")
            assert len(sensors) == 2
            assert all("list" in entity.attributes for entity in sensors)

            before = requests.copy()
            stops = {s.attributes["stop_name"]: s.entity_id for s in sensors}

            async def query(stop, day, **fields):
                return await hass.services.async_call(
                    DOMAIN,
                    "get_departures",
                    {"entity_id": stops[stop], "date": day, **fields},
                    blocking=True,
                    return_response=True,
                )

            with patch(
                "custom_components.mpk_lodz.services.datetime", wraps=datetime
            ) as clock:
                clock.now.return_value = datetime(2026, 12, 10, 10, tzinfo=UTC)
                stop = "Łódź Fabryczna"
                assert not (await query(stop, "2026-12-11"))["list"]
                result = await query(
                    stop, "2026-12-12", line="10a", start_time="12:10", end_time="12:14"
                )
                assert result["stop_name"] == stop
                assert result["date"] == "2026-12-12"
                assert [r["departure"] for r in result["list"]] == ["12:10", "12:12"]
                assert all(
                    r["delay"] is None and r["scheduled_departure"] == r["departure"]
                    for r in result["list"]
                )
                assert all(r["realtime"] == 0 for r in result["list"])
                json_result = await query(
                    stop, "2026-12-12", line="10a", start_time="12:10", end_time="12:14", json=True
                )
                try:
                    res = json.loads(json_result["list"])
                except Exception:
                    raise AssertionError(
                        f"Service returned invalid JSON in list attribute: {json_result['list']}"
                    )
                assert res == result["list"]
                night = await query("Gdańska", "2026-12-13", end_time="01:00")
                assert len(night["list"]) == 5
                assert night["list"][0]["departure"] == "00:01"
                assert not (await query(stop, "2026-12-12", line="N3"))["list"]

                async def lookup(**fields):
                    return await hass.services.async_call(
                        DOMAIN,
                        "get_departures",
                        {"date": "2026-12-12", **fields},
                        blocking=True,
                        return_response=True,
                    )

                auto = await lookup(line="10A")
                assert auto["stop_name"] == stop and len(auto["list"]) == 5
                other = await lookup(line="10A", stop="gdanska", direction="retkinia")
                assert other["stop_name"] == "Gdańska"
                assert len(other["list"]) == 3
                assert (await lookup())["status"] == "choose_stop"
                assert (await lookup(line="96"))["status"] == "specify_stop"
                assert (await lookup(stop="0002", line="10A")) == auto
            scripts = yaml.safe_load((source / "examples/assist_pl.yaml").read_text())
            assert await async_setup_component(hass, "script", {"script": scripts})
            with patch(
                "custom_components.mpk_lodz.services.datetime", wraps=datetime
            ) as clock:
                clock.now.return_value = datetime(2026, 12, 10, 10, tzinfo=UTC)
                with patch(
                    "homeassistant.util.dt.now", return_value=clock.now.return_value
                ):
                    answer = await hass.services.async_call(
                        "script",
                        "mpk_odjazdy",
                        {"linia": "10A", "dni": 2},
                        blocking=True,
                        return_response=True,
                    )
                assert answer == auto
            assert requests == before

            now = datetime(2026, 12, 4, 13, 2, tzinfo=UTC)
            upcoming = int(now.timestamp()) + 480
            with patch(
                "custom_components.mpk_lodz.sensor.datetime", wraps=datetime
            ) as clock:
                clock.now.return_value = now
                coordinator.async_set_updated_data(
                    {
                        board_id: (
                            Departure(upcoming, "16", "DĄBROWA NIŻSZA", "live", 0),
                            Departure(
                                upcoming + 60, "10A", "Retkinia", "scheduled", None
                            ),
                        )
                        for board_id in coordinator.data
                    }
                )
            sensors = hass.states.async_all("sensor")
            assert {sensor.attributes["stop_name"] for sensor in sensors} == {
                "Gdańska",
                "Łódź Fabryczna",
            }
            for sensor in sensors:
                assert sensor.state == "16, kier. DĄBROWA NIŻSZA: 14:10 (8m)"
                try:
                    rows = json.loads(sensor.attributes["list"])
                except Exception:
                    raise AssertionError(
                        f"Sensor {sensor.entity_id} has invalid JSON in list attribute"
                    )
                assert len(rows) == 2
                realtime, scheduled = rows
                assert realtime["realtime"] == 1
                assert realtime["delay"] == 0
                assert realtime["scheduled_departure"] == "14:10"
                assert scheduled["realtime"] == 0
                assert scheduled["delay"] is None
                assert scheduled["scheduled_departure"] == "14:11"
                assert "source" not in realtime and "source" not in scheduled

            coordinator.async_set_updated_data(
                {board_id: () for board_id in coordinator.data}
            )
            for sensor in hass.states.async_all("sensor"):
                assert sensor.state == STATE_UNKNOWN
                assert sensor.attributes["list"] == "[]"
    finally:
        await hass.async_stop(force=True)
