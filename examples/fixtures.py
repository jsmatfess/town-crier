"""Fictional venue shared by the offline adapter examples."""

import json
from urllib.parse import urljoin

from town_crier import Source, Venue

from .tricky_calendars import replay

BASE = "https://music.example.org/"
HALL = Venue("River Room", "1 Main Street", "Lowell")


def run(adapter, index="", *, pages=None, category="Music", **options):
    """Serve the index at / and any linked pages at their exact request URLs."""
    source = Source("river-room", HALL.name, BASE, adapter, category=category, venue=HALL, **options)
    responses = {BASE: index}
    for path, body in (pages or {}).items():
        responses[urljoin(BASE, path)] = body if isinstance(body, str) else json.dumps(body)
    return replay(source, responses)
