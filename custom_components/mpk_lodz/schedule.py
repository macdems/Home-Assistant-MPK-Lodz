"""Build and query the local index of Łódź GTFS data."""

from __future__ import annotations

import csv
import sqlite3
import unicodedata
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from io import BytesIO, TextIOWrapper
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from .const import WARSAW

INDEX_VERSION = 2
WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)


def normalize(value: str) -> str:
    """Compare Polish text independently of case, accents and punctuation."""
    value = unicodedata.normalize("NFKD", value.casefold().replace("ł", "l"))
    text = "".join(
        char if char.isalnum() else " "
        for char in value
        if not unicodedata.combining(char)
    )
    return " ".join(text.split())


def service_origin(day: date) -> int:
    """Return GTFS service-day zero, 12 elapsed hours before local noon."""
    noon = datetime.combine(day, time(12), WARSAW)
    return int(noon.astimezone(UTC).timestamp()) - 12 * 3600


def gtfs_seconds(value: str) -> int:
    """Convert a possibly after-midnight GTFS time to service-day seconds."""
    hours, minutes, seconds = map(int, value.split(":"))
    return hours * 3600 + minutes * 60 + seconds


@dataclass(frozen=True, slots=True)
class Stop:
    """A boarding stop from the Łódź stop catalog."""

    id: str
    code: str
    name: str

    @property
    def label(self) -> str:
        """Show the public code alongside the stop name."""
        return f"{self.name} [{self.code or self.id}]"


@dataclass(frozen=True, slots=True)
class Visit:
    """Scheduled information needed to decode a realtime stop update."""

    trip_id: str
    sequence: int
    stop_id: str
    service_id: str
    line: str
    direction: str
    arrival: int
    departure: int
    pickup: bool
    terminal: bool


_SELECT_VISITS = """
    SELECT v.trip_id, v.sequence, v.stop_id, t.service_id, r.line,
           COALESCE(NULLIF(v.headsign, ''), t.direction), v.arrival, v.departure, v.pickup,
           v.sequence = (SELECT MAX(sequence) FROM visits WHERE trip_id = t.id)
    FROM visits v
    JOIN trips t ON t.id = v.trip_id
    JOIN routes r ON r.id = t.route_id
"""


@contextmanager
def _rows(archive: ZipFile, name: str) -> Iterator[csv.DictReader]:
    with TextIOWrapper(
        archive.open(f"{name}.txt"), encoding="utf-8-sig", newline=""
    ) as stream:
        yield csv.DictReader(stream)


def _stop_times(rows: csv.DictReader) -> Iterator[tuple]:
    for row in rows:
        arrival = row["arrival_time"] or row["departure_time"]
        departure = row["departure_time"] or arrival
        if departure:
            yield (
                row["trip_id"],
                int(row["stop_sequence"]),
                row["stop_id"],
                gtfs_seconds(arrival),
                gtfs_seconds(departure),
                row.get("stop_headsign", ""),
                row.get("pickup_type") != "1",
            )


class Schedule:
    """A persistent read-only schedule index, replaced atomically on import."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(f"{self.path.as_uri()}?mode=ro", uri=True)

    def metadata(self) -> dict[str, str] | None:
        """Read HTTP validators from an index with the current schema."""
        if not self.path.is_file():
            return None
        try:
            with closing(self._connect()) as db:
                if db.execute("PRAGMA user_version").fetchone()[0] == INDEX_VERSION:
                    return dict(db.execute("SELECT key, value FROM metadata"))
        except sqlite3.Error:
            return None
        return None

    def import_archive(self, payload: bytes, metadata: dict[str, str]) -> None:
        """Stream relevant CSV rows into a new index before replacing the old one."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            dir=self.path.parent, suffix=".sqlite", delete=False
        ) as file:
            staging = Path(file.name)
        try:
            with (
                ZipFile(BytesIO(payload)) as archive,
                closing(sqlite3.connect(staging)) as db,
            ):
                db.executescript(
                    """
                    PRAGMA journal_mode = OFF;
                    PRAGMA synchronous = OFF;
                    CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT);
                    CREATE TABLE stops (id TEXT PRIMARY KEY, code TEXT, name TEXT);
                    CREATE TABLE routes (id TEXT PRIMARY KEY, line TEXT);
                    CREATE TABLE trips (
                        id TEXT PRIMARY KEY, service_id TEXT, route_id TEXT, direction TEXT
                    );
                    CREATE TABLE visits (
                        trip_id TEXT, sequence INTEGER, stop_id TEXT,
                        arrival INTEGER, departure INTEGER, headsign TEXT, pickup INTEGER,
                        PRIMARY KEY (trip_id, sequence)
                    ) WITHOUT ROWID;
                    CREATE TABLE calendar (service_id TEXT, first TEXT, last TEXT, weekdays TEXT);
                    CREATE TABLE exceptions (service_id TEXT, day TEXT, kind TEXT);
                    """
                )
                with _rows(archive, "stops") as rows:
                    db.executemany(
                        "INSERT INTO stops VALUES (?, ?, ?)",
                        (
                            (r["stop_id"], r.get("stop_code", ""), r["stop_name"])
                            for r in rows
                        ),
                    )
                with _rows(archive, "routes") as rows:
                    db.executemany(
                        "INSERT INTO routes VALUES (?, ?)",
                        (
                            (r["route_id"], r["route_short_name"] or r["route_id"])
                            for r in rows
                        ),
                    )
                with _rows(archive, "trips") as rows:
                    db.executemany(
                        "INSERT INTO trips VALUES (?, ?, ?, ?)",
                        (
                            (
                                r["trip_id"],
                                r["service_id"],
                                r["route_id"],
                                r.get("trip_headsign", ""),
                            )
                            for r in rows
                        ),
                    )
                with _rows(archive, "stop_times") as rows:
                    db.executemany(
                        "INSERT INTO visits VALUES (?, ?, ?, ?, ?, ?, ?)",
                        _stop_times(rows),
                    )
                db.execute("CREATE INDEX visits_by_stop ON visits (stop_id)")
                files = set(archive.namelist())
                if "calendar.txt" in files:
                    with _rows(archive, "calendar") as rows:
                        db.executemany(
                            "INSERT INTO calendar VALUES (?, ?, ?, ?)",
                            (
                                (
                                    r["service_id"],
                                    r["start_date"],
                                    r["end_date"],
                                    "".join(r[d] for d in WEEKDAYS),
                                )
                                for r in rows
                            ),
                        )
                if "calendar_dates.txt" in files:
                    with _rows(archive, "calendar_dates") as rows:
                        db.executemany(
                            "INSERT INTO exceptions VALUES (?, ?, ?)",
                            (
                                (r["service_id"], r["date"], r["exception_type"])
                                for r in rows
                            ),
                        )
                for table in ("stops", "routes", "trips", "visits"):
                    if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None:
                        raise ValueError(f"Empty GTFS table: {table}")
                if not files.intersection({"calendar.txt", "calendar_dates.txt"}):
                    raise ValueError("GTFS has no service calendar")
                db.executemany("INSERT INTO metadata VALUES (?, ?)", metadata.items())
                db.execute(f"PRAGMA user_version = {INDEX_VERSION}")
                db.commit()
            staging.replace(self.path)
        finally:
            staging.unlink(missing_ok=True)

    def stops(self) -> dict[str, Stop]:
        """Get the catalog shared by all config subentries."""
        with closing(self._connect()) as db:
            return {row[0]: Stop(*row) for row in db.execute("SELECT * FROM stops")}

    @contextmanager
    def reader(self) -> Iterator[ScheduleReader]:
        """Read all data for a poll from the same revision of the index."""
        with closing(self._connect()) as db:
            yield ScheduleReader(db)


class ScheduleReader:
    """Queries against one immutable revision of the local index."""

    def __init__(self, db: sqlite3.Connection) -> None:
        self._db = db

    def service_origins(self, now: datetime) -> dict[str, list[int]]:
        """Return service-day timestamps for trips that can still depart."""
        first_day = now.astimezone(WARSAW).date() - timedelta(days=2)
        first_key = first_day.strftime("%Y%m%d")
        calendars = self._db.execute(
            "SELECT * FROM calendar WHERE last >= ?", (first_key,)
        )
        services: dict[str, set[int]] = {}
        for service, first, last, weekdays in calendars:
            day = max(first_day, date.fromisoformat(first))
            last_day = date.fromisoformat(last)
            origins = services.setdefault(service, set())
            while day <= last_day:
                if weekdays[day.weekday()] == "1":
                    origins.add(service_origin(day))
                day += timedelta(days=1)
        exceptions = self._db.execute(
            "SELECT * FROM exceptions WHERE day >= ?", (first_key,)
        )
        for service, day, kind in exceptions:
            origin = service_origin(date.fromisoformat(day))
            origins = services.setdefault(service, set())
            if kind == "1":
                origins.add(origin)
            elif kind == "2":
                origins.discard(origin)
        return {service: sorted(origins) for service, origins in services.items()}

    def visit(self, trip_id: str, sequence: int | None, stop_id: str) -> Visit | None:
        """Resolve the scheduled visit by sequence or unambiguous stop ID."""
        condition = "v.sequence = ?" if sequence is not None else "v.stop_id = ?"
        value = sequence if sequence is not None else stop_id
        rows = self._db.execute(
            f"{_SELECT_VISITS} WHERE v.trip_id = ? AND {condition} LIMIT 2",
            (trip_id, value),
        ).fetchall()
        if len(rows) == 1 and (not stop_id or rows[0][2] == stop_id):
            return Visit(*rows[0])
        return None

    def first_visit(self, trip_id: str) -> Visit | None:
        """Get the first scheduled stop of a known trip."""
        row = self._db.execute(
            f"{_SELECT_VISITS} WHERE v.trip_id = ? ORDER BY v.sequence LIMIT 1",
            (trip_id,),
        ).fetchone()
        return Visit(*row) if row else None

    def boarding_visits(self, stop_id: str) -> Iterator[Visit]:
        """Get all scheduled boardings at a stop, excluding terminal arrivals."""
        rows = self._db.execute(
            f"""
            {_SELECT_VISITS}
            WHERE v.stop_id = ? AND v.pickup = 1
                AND v.sequence < (SELECT MAX(sequence) FROM visits WHERE trip_id = t.id)
            """,
            (stop_id,),
        )
        return (Visit(*row) for row in rows)
