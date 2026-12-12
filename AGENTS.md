# Working on MPK Łódź

The Home Assistant integration lives in `custom_components/mpk_lodz`. It supports Home Assistant 2025.10 and later and is distributed through Marketplace (formerly HACS) as a custom integration.

## Integration behavior

- Keep a single installation-wide coordinator. It fetches one GTFS-RT `trip_updates.bin` snapshot for all configured stops and lines at the interval set in the integration options.
- Preserve the last snapshot between configured downloads. Refresh the departure lists and countdowns independently of network traffic.
- Keep the static GTFS schedule in a persistent local index. Use conditional HTTP requests when checking for a fresh archive. Import new data off the event loop and replace the old index only after a successful import.
- Return up to five upcoming departures per matching line for each stop configuration, ordered by predicted or scheduled time. Attributes should expose the JSON-compatible `list` documented in the README. Set the integer flag `realtime` (0 or 1) to indicate whether realtime data adjusted the departure or confirmed it is on time.
- Apply GTFS service calendars, service-day times past midnight, cancellation and skipped-stop information, and delay propagation. Use the schedule when a prediction is unavailable.
- Preserve the `mpk_lodz` domain, legacy stop settings, and existing entity identifiers when changing configuration or entity setup.
- Update the English and Polish translations when adding or changing UI fields. Keep `strings.json` aligned with `translations/en.json`.

## Verification

Run the regression tests as described in the README. The Home Assistant flow tests cover stop setup, polling options, shared BIN requests, scheduled fallback, and conditional ZIP refreshes. Use small synthetic feeds for repeatable tests. When validating against the city feeds, keep downloaded archives, BIN snapshots, and generated SQLite databases outside the repository.

## Releases

Update the integration manifest version before pushing a version tag. The release workflow packages the integration files directly at the root of `mpk_lodz.zip` for Marketplace. Keep the ZIP filename in sync with `hacs.json`. Declare Python dependencies in `manifest.json` so Home Assistant can install them before loading the integration.
