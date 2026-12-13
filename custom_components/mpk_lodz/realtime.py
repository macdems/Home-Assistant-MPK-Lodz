"""Merge GTFS-RT predictions with the published schedule."""

from bisect import bisect_right, insort
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from google.transit import gtfs_realtime_pb2 as gtfs

from .const import MAX_DEPARTURES, MAX_FEED_AGE, WARSAW
from .schedule import Schedule, ScheduleReader, Visit, normalize, service_origin

StopTimeUpdate = gtfs.TripUpdate.StopTimeUpdate


def split_filter(value: str) -> list[str]:
    """Trim the comma-delimited filters from the form."""
    return [item for chunk in value.split(",") if (item := chunk.strip())]


@dataclass(frozen=True, slots=True)
class Board:
    """One configured stop with optional filters."""

    id: str
    stop_id: str
    lines: frozenset[str]
    directions: tuple[str, ...]
    extra_direction: str = ""

    def matches(self, visit: Visit) -> bool:
        """Check line and direction independently."""
        return (
            (not self.lines or visit.line.casefold() in self.lines)
            and (
                not self.directions
                or any(value in normalize(visit.direction) for value in self.directions)
            )
            and (
                not self.extra_direction
                or self.extra_direction in normalize(visit.direction)
            )
        )


@dataclass(frozen=True, order=True, slots=True)
class Departure:
    """One upcoming boarding opportunity."""

    timestamp: int
    line: str
    direction: str
    trip_id: str
    delay: int | None = field(compare=False)

    @property
    def realtime(self) -> bool:
        """A zero-second prediction still comes from GTFS-RT."""
        return self.delay is not None

    def as_dict(self) -> dict[str, str | int | None]:
        """Serialize the shared sensor and action fields in local time."""
        scheduled = self.timestamp - (self.delay or 0)
        return {
            "line": self.line,
            "direction": self.direction,
            "departure": datetime.fromtimestamp(self.timestamp, WARSAW).strftime("%H:%M"),
            "scheduled_departure": datetime.fromtimestamp(scheduled, WARSAW).strftime("%H:%M"),
            "departure_ts": self.timestamp,
            "delay": self.delay,
            "realtime": int(self.realtime),
        }


@dataclass(slots=True)
class TripPrediction:
    """Realtime adjustments for one scheduled instance of a trip."""

    cancelled: bool = False
    trip_delay: int | None = None
    skipped: set[int] = field(default_factory=set)
    changes_at: list[int] = field(default_factory=list)
    delays: list[int | None] = field(default_factory=list)

    def delay_at(self, sequence: int) -> int | None:
        index = bisect_right(self.changes_at, sequence)
        return self.delays[index - 1] if index else self.trip_delay


def decode_snapshot(payload: bytes, now: datetime) -> gtfs.FeedMessage:
    """Validate the snapshot before using any of its predictions."""
    feed = gtfs.FeedMessage.FromString(payload)
    if not feed.IsInitialized() or not feed.header.timestamp:
        raise ValueError("GTFS-RT feed has no valid header timestamp")
    if feed.header.incrementality != gtfs.FeedHeader.FULL_DATASET:
        raise ValueError("Expected a complete GTFS-RT snapshot")
    if abs(now.timestamp() - feed.header.timestamp) > MAX_FEED_AGE.total_seconds():
        raise ValueError("GTFS-RT snapshot timestamp is outside the freshness window")
    return feed


def _event(update: StopTimeUpdate, visit: Visit) -> tuple[int | None, int | None, int]:
    for event, scheduled in (
        (update.departure, visit.departure),
        (update.arrival, visit.arrival),
    ):
        stamp = event.time if event.HasField("time") and event.time > 0 else None
        delay = event.delay if event.HasField("delay") else None
        if stamp is not None or delay is not None:
            return stamp, delay, scheduled
    return None, None, visit.departure


def _trip_predictions(
    feed: gtfs.FeedMessage, reader: ScheduleReader, origins: dict[str, list[int]]
) -> dict[tuple[str, int], TripPrediction]:
    results = {}
    for entity in feed.entity:
        if entity.is_deleted or not entity.HasField("trip_update"):
            continue
        update = entity.trip_update
        trip = update.trip
        if trip.schedule_relationship not in (
            gtfs.TripDescriptor.SCHEDULED,
            gtfs.TripDescriptor.CANCELED,
        ):
            continue
        reference = update.timestamp or feed.header.timestamp
        if abs(feed.header.timestamp - reference) > MAX_FEED_AGE.total_seconds():
            continue

        visits = []
        for stop in update.stop_time_update:
            seq = stop.stop_sequence if stop.HasField("stop_sequence") else None
            if (seq is not None or stop.stop_id) and (
                visit := reader.visit(trip.trip_id, seq, stop.stop_id)
            ):
                visits.append((visit, stop))
        visits.sort(key=lambda pair: pair[0].sequence)
        anchor = next((visit for visit, _ in visits), None) or reader.first_visit(
            trip.trip_id
        )
        if anchor is None:
            continue

        if trip.start_date:
            try:
                origin = service_origin(
                    datetime.strptime(trip.start_date, "%Y%m%d").date()
                )
            except ValueError:
                continue
        elif candidates := origins.get(anchor.service_id):
            stamp, delay, scheduled = (
                _event(visits[0][1], anchor)
                if visits
                else (None, None, anchor.departure)
            )
            expected_origin = (stamp or reference) - scheduled - (delay or 0)
            origin = min(candidates, key=lambda value: abs(value - expected_origin))
            # Without start_date, a one-day-old instance must not modify tomorrow's trip.
            if abs(origin - expected_origin) >= 12 * 3600:
                continue
        else:
            continue

        prediction = TripPrediction(
            cancelled=trip.schedule_relationship == gtfs.TripDescriptor.CANCELED,
            trip_delay=update.delay if update.HasField("delay") else None,
        )
        for visit, stop in visits:
            if stop.schedule_relationship == StopTimeUpdate.SKIPPED:
                prediction.skipped.add(visit.sequence)
                continue
            stamp, delay, scheduled = _event(stop, visit)
            if stop.schedule_relationship == StopTimeUpdate.NO_DATA:
                delay = None
            elif stamp is not None:
                delay = stamp - (origin + scheduled)
            elif delay is None:
                continue
            prediction.changes_at.append(visit.sequence)
            prediction.delays.append(delay)
        key = (trip.trip_id, origin)
        if key not in results or not results[key].cancelled:
            results[key] = prediction
    return results


def departures_by_board(
    schedule: Schedule,
    boards: tuple[Board, ...],
    now: datetime,
    feed: gtfs.FeedMessage | None,
) -> dict[str, tuple[Departure, ...]]:
    """Collect the next five departures independently for every matching line."""
    selections: dict[str, list[Board]] = defaultdict(list)
    for board in boards:
        selections[board.stop_id].append(board)
    now_ts = now.timestamp()
    results = {}

    with schedule.reader() as reader:
        origins = reader.service_origins(now)
        predictions = (
            _trip_predictions(feed, reader, origins) if feed is not None else {}
        )
        for stop_id, stop_boards in selections.items():
            lines: dict[str, dict[str, list[Departure]]] = {
                board.id: defaultdict(list) for board in stop_boards
            }
            for visit in reader.boarding_visits(stop_id):
                buckets = [
                    lines[board.id][visit.line]
                    for board in stop_boards
                    if board.matches(visit)
                ]
                if not buckets:
                    continue
                for origin in origins.get(visit.service_id, ()):
                    delay = None
                    if prediction := predictions.get((visit.trip_id, origin)):
                        if prediction.cancelled or visit.sequence in prediction.skipped:
                            continue
                        delay = prediction.delay_at(visit.sequence)
                    stamp = origin + visit.departure + (delay or 0)
                    if stamp < now_ts:
                        continue
                    for bucket in buckets:
                        if (
                            len(bucket) == MAX_DEPARTURES
                            and stamp > bucket[-1].timestamp
                        ):
                            continue
                        insort(
                            bucket,
                            Departure(
                                stamp,
                                visit.line,
                                visit.direction,
                                visit.trip_id,
                                delay,
                            ),
                        )
                        if len(bucket) > MAX_DEPARTURES:
                            bucket.pop()
            results.update(
                {
                    key: tuple(
                        sorted(item for bucket in per_line.values() for item in bucket)
                    )
                    for key, per_line in lines.items()
                }
            )
    return results
