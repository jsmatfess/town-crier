# Calendar Scrapers

Read public event calendars into Python objects with dates, local times, venues,
prices, status and links back to the publisher. A weekly class can become six
listings, a cancelled performance can carry its status, and a date with no
published start time can stay untimed.

The library includes 114 adapter names. Some cover a platform such as iCalendar,
The Events Calendar, LibCal or Squarespace. Others recognize a single publisher's
HTML or schedule conventions. The adapter registry lives in
[feeds.py](calendar_scrapers/feeds.py).

## Try it offline

Use Python 3.12 or newer. From a checkout, run these commands in a shell on
macOS or Linux.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python examples/offline.py
```

The [sample feed](examples/library.ics) repeats weekly, skips December 19 and
continues into January. The [example](examples/offline.py) expands a 14-day
window beginning December 12, including the final day.

```text
2026-12-12 14:00 Board game afternoon at Library
2026-12-26 14:00 Board game afternoon at Library
```

## Read a publisher's calendar

Copy [examples/sources.toml](examples/sources.toml) to `sources.local.toml`.
The example domains are placeholders. Replace the library URL, iCalendar feed
and venue with a public calendar you have permission to read. Give it a unique
ID. Some adapters recognize specific publisher IDs and apply corrections to
those calendars.

```python
from datetime import date
from calendar_scrapers import fetch, read_sources

library = read_sources("sources.local.toml")["library"]
snapshot = fetch(library, date.today())
for event in snapshot.listings:
    print(event.start_date, event.start_time or "Time pending", event.title, event.url)
```

Use `parse_ical(source, day, data)` to parse iCalendar bytes without fetching.
Use `fetch(source, day)` for a network read with the source's configured
filters. Both return a [Snapshot](calendar_scrapers/feed_common.py).
Its optional `through` date describes coverage. Check `withdrawn_keys` and
`unverified_keys` before deciding what to do with earlier listings.
A network or parsing error is a reason to keep the last good data.

## Scope and limits

- The [data model](calendar_scrapers/model.py) was designed for in-person events
  in Massachusetts, New Hampshire and Illinois. It assumes Central time for
  Illinois and Eastern time elsewhere. Some adapters skip online events,
  notices or listings without a verified venue.
- The publisher-specific adapters can depend on venue mappings, page structure
  or a particular season. Check their output against the original calendar.
  The examples use fictional sources. Supply your own registry.
- Respect publisher terms and request limits. The HTTP client spaces reads to
  each host within the Python process and backs off on rate limits. Running
  multiple processes multiplies traffic. It connects directly to public HTTP
  and HTTPS addresses on standard ports. Keep credentials out of feed URLs.

## Development

Install with `python -m pip install -e .` and run
`python -m unittest discover -s tests`. The tests use local fixtures and mocked
responses. They cover selected adapters and shared behavior. Live publisher
compatibility can change independently.
