# MPK Łódź for Home Assistant

This integration shows the next five departures per line at your chosen stops. It combines the published GTFS schedule with GTFS Realtime predictions from [Open Data Łódź](https://otwarte.miasto.lodz.pl/transport_komunikacja/). It works without an account or API key.

## Installation and setup

Requires Home Assistant 2025.10 or later.

1. In Marketplace (formerly HACS), add [this repository](https://github.com/macdems/Home-Assistant-MPK-Lodz) as a custom repository of type **Integration**, then download **MPK Łódź**. For a manual installation, download `mpk_lodz.zip` from the [latest release](https://github.com/macdems/Home-Assistant-MPK-Lodz/releases/latest) and extract it into `config/custom_components/mpk_lodz/`.
2. Restart Home Assistant. Go to **Settings → Devices & services → Add integration** and select **MPK Łódź**. The first setup downloads the schedule and builds a local SQLite index. This can take a few minutes.
3. On the integration page, select **Add stop**. Search by stop name, public number, or GTFS stop ID. You can enter comma-separated lines and destination names or fragments. Leave a filter blank to include all matches.
4. To change how often the integration fetches realtime data, open the integration options. The default is 30 seconds. The available intervals range from 15 to 600 seconds.

Home Assistant automatically installs the pinned `gtfs-realtime-bindings` dependency from the integration manifest.

Each stop configuration has its own sensor. To create separate boards for the same stop, add it again with different filters. If a board includes several lines, each line has its own five-departure limit and the combined list is sorted by departure time.

## Sensor data

The sensor state shows the next departure, for example `16, kier. DĄBROWA NIŻSZA: 14:10 (8m)`. It is `unknown` when the list is empty. The `stop_name` attribute contains the stop name from GTFS.

The `list` attribute contains a JSON string representing an array of objects like the following.

```json
[
  {
    "line": "10A",
    "direction": "Retkinia",
    "departure": "13:44",
    "scheduled_departure": "13:42",
    "delay": 120,
    "departure_ts": 1796561040,
    "time_to_departure": 4,
    "seconds_to_departure": 250,
    "realtime": true
  },
  {
    "line": "10A",
    "direction": "Retkinia",
    "departure": "13:54",
    "scheduled_departure": "13:54",
    "delay": null,
    "departure_ts": 1796561640,
    "time_to_departure": 14,
    "seconds_to_departure": 850,
    "realtime": false
  }
]
```

| Field                                       | Meaning                                                                                                                                                                           |
|---------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `line`                                      | Public line number or label.                                                                                                                                                      |
| `direction`                                 | Destination from the GTFS schedule.                                                                                                                                               |
| `departure`                                 | Departure time as `HH:MM` in the `Europe/Warsaw` time zone.                                                                                                                       |
| `scheduled_departure`                       | Original timetable time in Warsaw (`HH:MM`).                                                                                                                                      |
| `delay`                                     | Signed seconds relative to the timetable. Positive means late, negative means early, `0` means predicted on time and `null` means no prediction.                                  |
| `departure_ts`                              | Unix timestamp in seconds, including the departure date.                                                                                                                          |
| `time_to_departure`, `seconds_to_departure` | Whole minutes and seconds remaining when the sensor last refreshed.                                                                                                               |
| `realtime`                                  | `true` means GTFS-RT supplied a prediction or delay, including delays carried forward from an earlier stop on the trip. `false` means the departure uses the published timetable. |

To get a Python list of dictionaries in a Home Assistant template, use `from_json` and substitute your sensor's entity ID.

```jinja
{{ (state_attr('sensor.mpk_lodz_your_stop_departures', 'list') or '[]') | from_json }}
```

The list is available in the current sensor attributes. Recorder stores the sensor state and skips the `list` attribute.

## Querying a future departure with Assist

Copy [the Polish script](examples/assist_pl.yaml) into `scripts.yaml`, reload scripts,
and expose **Odjazdy MPK Łódź** to an AI conversation agent with device control.
The script assumes Home Assistant uses Europe/Warsaw. Try “O której pojutrze rano
odjeżdża dziewięćdziesiąt sześć?” or “Kiedy odjeżdża linia 10A z przystanku 0002?”.
The agent supplies a day offset and local times. Home Assistant computes the date.

To test the response directly in Developer Tools → Actions, choose a date in the local timetable.

```yaml
action: mpk_lodz.get_departures
data:
  line: "96"
  date: "2026-12-14"
  start_time: "06:00:00"
  end_time: "12:00:00"
```

Only `date` is required. Times default to the whole local day, including the start
and excluding the end. Past departures are omitted. The action returns up to five
departures per line within the window, using the cached snapshot for today and
the local timetable for future dates. Queries never download either feed.

- With no stop, an explicit line assignment takes priority. Otherwise the action checks configured stops for service by that line, even if their sensors filter it out.
- Pass `stop` to search the whole catalog by public code (keep leading zeros) or name. Use `direction` to narrow results by destination. Alternatively pass `entity_id` to respect a specific sensor's filters.
- The response includes `status`, `list` and, for a resolved stop, `stop_name` and `date`. Each row includes line, direction, departure, scheduled_departure, departure_ts, delay and realtime. For `choose_stop`, ask the user to select from `stops` (up to ten suggestions). For `specify_stop`, ask for a stop name or code. An empty `no_data` result can also mean the date falls outside the published schedule.

## Feed updates

- One download of `trip_updates.bin` covers all stops and lines. Between downloads, the integration keeps the last set of delays and recalculates departure lists and countdowns locally every 15 seconds.
- If a trip lacks a realtime prediction or the BIN feed is unavailable or stale, the integration uses the published timetable. Realtime trip cancellations and skipped stops are excluded.
- The integration stores the schedule and its HTTP validators locally. It checks `GTFS.zip` once a day. A `304 Not Modified` response avoids downloading the archive. Archive updates run in the background. A 16 MB archive currently builds an index of approximately 120 MB.

## Upgrading from the previous integration

Point Marketplace to this repository or replace the integration files manually, then restart Home Assistant. Keep the existing **MPK Łódź** entry in **Devices & services**. The component retains the `mpk_lodz` domain and reuses existing entity identifiers. It matches old stop numbers to GTFS stop codes and old stop IDs to GTFS stop IDs. If a stop becomes unavailable after the upgrade, edit it and choose the matching stop from the catalog.

Cards and automations that used HTML table attributes or counted departures from the numeric sensor state can use the `list` attribute.

## Tests

To run the regression tests against the minimum supported Home Assistant release, use a Python 3.13 environment.

```bash
python -m pip install 'homeassistant==2025.10.0' 'pycares<5' 'gtfs-realtime-bindings==2.0.0' pytest pytest-asyncio
python -m pytest -q -o asyncio_default_fixture_loop_scope=function
```

## Sources and license

Transport data comes from [Open Data Łódź](https://otwarte.miasto.lodz.pl/transport_komunikacja/). This code is available under the [MIT license](LICENSE).
