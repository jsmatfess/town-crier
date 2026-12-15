"""Expand a recurring event with one skipped date, without network access."""

from datetime import date
from pathlib import Path

from calendar_scrapers import parse_ical, read_sources

here = Path(__file__).parent
source = read_sources(here / "sources.toml")["library"]
calendar = (here / "library.ics").read_bytes()
snapshot = parse_ical(source, date(2026, 12, 12), calendar)
for event in snapshot.listings:
    print(event.start_date, event.start_time, event.title, "at", event.venue.name)
