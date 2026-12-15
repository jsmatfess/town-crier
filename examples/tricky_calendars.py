"""Run three real adapters against small, fictional publisher responses."""

import json
from datetime import date
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from town_crier import Source, Venue, fetch

TODAY = date(2026, 12, 14)


def replay(source, pages):
    """Replace only the HTTP read. Unexpected requests cannot go to the network."""
    def read(url, *args, **kwargs):
        return pages[url].encode(), ""

    with patch("town_crier.http.read_page", side_effect=read):
        return fetch(source, TODAY)


def winter_market():
    """Skip a market closure across New Year using the verified season."""
    # This ID selects a publisher-specific rule for the winter of 2026–27.
    source = Source("ma-hopkintonwintermarket-nature", "Winter Market",
                    "https://market.example.org/faq", "winter-market",
                    venue=Venue("Market Hall", "98 Hayden Rowe St", "Hopkinton"),
                    include_titles=("Winter Market",))
    faq = """
    <h2>Where and when?</h2>
    <p>98 Hayden Rowe St, every Sunday 10am-2pm from December 20 through January 3.
    There will be no market on December 27.</p>
    """
    return replay(source, {source.url: faq})


def concert(machine_time="14:00"):
    """Reconcile visible concert times with metadata and find the second show."""
    source = Source("concerts", "Winter Concerts", "https://music.example.org/",
                    "groton-hill", venue=Venue("Concert Hall", "1 Main St", "Groton"),
                    include_titles=("Winter Chorus",))
    # The index only links to the show. The metadata lists just the matinee.
    index = """
    <a class="wpem-event-action-url" href="/shows/chorus">
      <h2 class="wpem-heading-text">Winter Chorus</h2>
    </a>
    """
    detail = f"""
    <time>Dec 20 Sun 02:00 PM</time>
    <h1>Winter Chorus</h1><p>Concert Hall</p>
    <p>2 shows! 2pm and 7:30 pm performances!</p>
    <script type="application/ld+json">
      {{"startDate": "2026-12-20 {machine_time}:00"}}
    </script>
    """
    return replay(source, {source.url: index, source.url + "shows/chorus": detail})


def workshops():
    endpoint = "https://arts.example.org/wp-json/tribe/events/v1/events"
    source = Source("studio", "Arts Center", "https://arts.example.org/events/", "tribe",
                    feed=endpoint + "?categories=workshops",
                    venue=Venue("Studio", "1 Main St", "Lowell"))
    pages = {
        "1": {
            "events": [{"id": 41, "title": "SOLD OUT | Screen Printing",
                        "url": source.url + "print", "start_date": "2026-12-18 17:30:00"}],
            # The publisher drops the category from its next-page link.
            "next_rest_url": endpoint + "?page=2",
        },
        "2": {
            "events": [{"id": 42, "title": "Clay &amp; Color",
                        "url": source.url + "clay", "start_date": "2026-12-19 11:00:00"}],
        },
    }

    def read(url, *args, **kwargs):
        query = parse_qs(urlsplit(url).query)
        if query.get("categories") != ["workshops"]:
            raise ValueError("The request lost the workshops filter")
        page = query.get("page", ["1"])[0]
        print(f"  Requesting page {page} with categories=workshops")
        return json.dumps(pages[page]).encode(), ""

    with patch("town_crier.http.read_page", side_effect=read):
        return fetch(source, TODAY)


def show(snapshot):
    for event in snapshot.listings:
        print(f"  {event.start_date} {event.start_time}  {event.title} ({event.status})")


if __name__ == "__main__":
    print("A winter market skips a Sunday and crosses New Year")
    show(winter_market())
    print("\nOne concert page lists two shows")
    show(concert())
    print("\nWhat if the metadata says 3 PM while the page says 2 PM?")
    try:
        concert(machine_time="15:00")
    except ValueError as error:
        print(f"  Stopped for review — {error}")
    print("\nTwo pages of workshops, one sold out")
    show(workshops())
