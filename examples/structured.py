"""Concerts embedded in JSON-LD, event feeds and ticketing widgets."""

import json

from .fixtures import BASE, run


def event(title, **fields):
    return {"@type": "MusicEvent", "name": title, "location": {"name": "River Room"},
            "startDate": "2026-12-19T20:00:00-05:00", **fields}


def markup(data):
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def structured_class_list():
    """Collapse a duplicate series entry and keep the shorter session and sold-out flag."""
    first = event("Winter Session", url=BASE + "session", endDate="2026-12-19T22:00",
                  offers={"availability": "https://schema.org/SoldOut", "price": 18})
    series = {**first, "endDate": "2027-01-16T22:00"}
    return run("structured-class-list", markup({"@graph": [series, first]}))


def structured_details():
    """Use a custom concert link selector and read the price range from the offer."""
    detail = markup(event("Harbor Quartet", offers={"lowPrice": 12, "highPrice": 30, "url": BASE + "buy"}))
    return run("structured-details", '<a class="gig" href="/harbor">Harbor Quartet</a>',
               listing_links="a.gig[href]", pages={"harbor": detail})


def wix_events():
    """Follow a second occurrence advertised only in the Wix warmup data."""
    data = {"appsWarmupData": {"140603ad-af8d-84a5-2c80-a0f60cb47351": {
        "EventsPageInitialState": {"upcomingOccurrencesSuggestions": [{"slug": "second"}]}
    }}}
    return run("wix-events", '<a href="/event-details/first">Jazz Lab</a>', pages={
        "event-details/first": markup(event("Jazz Lab"))
        + f'<script id="wix-warmup-data">{json.dumps(data)}</script>'
        + '<a data-hook="rsvp-button" href="/reserve">RSVP</a>',
        "event-details/second": markup(event("Jazz Lab", startDate="2026-12-26T20:00:00-05:00")),
    })


def schema_index():
    """Follow an ItemList and skip an online-only performance on the same page."""
    index = markup({"@type": "ItemList", "itemListElement": [{"url": BASE + "show"}]})
    return run("schema-index", index, pages={"show": markup([
        event("Radio Hour", location={"@type": "VirtualLocation"}),
        event("Studio Audience", isAccessibleForFree=True),
    ])})


def bandzoogle():
    """Discover the gig from a share button and use the tour stop's address."""
    return run("bandzoogle", '<button data-share-dialog-url-value="/event/17">Share</button>',
               pages={"event/17": markup(event("The Headlands", location={
                   "name": "Hilltop Stage", "address": "2 Broad St, Salem, MA",
               }))})


def eventbrite_organizer():
    """Use the next bookable start for a series and check every ticket tier."""
    path = "/e/piano-tickets-123"
    opening = {"url": BASE.rstrip("/") + path, "start_date": "2026-12-23", "start_time": "19:30"}
    index_data = {"props": {"pageProps": {"upcomingEvents": [opening]}}}
    details = {"props": {"pageProps": {"context": {"basicInfo": {"isSeries": True}}}}}
    concert = event("Piano Nights", offers=[{"availability": "SoldOut"}, {"availability": "OutOfStock"}])
    return run("eventbrite-organizer", f"""
    <div data-testid="organizer-upcoming"><a class="event-card-link" href="{path}">Piano Nights</a></div>
    <script id="__NEXT_DATA__">{json.dumps(index_data)}</script>""",
               pages={path: markup(concert) + f'<script id="__NEXT_DATA__">{json.dumps(details)}</script>'})


def tribe():
    """Normalize a WordPress API event with a venue array and a separate ticket URL."""
    show = {"id": 12, "title": "Roots &amp; Branches", "start_date": "2026-12-19 20:00:00",
            "url": BASE + "roots", "website": BASE + "tickets", "cost": "$15",
            "venue": [{"venue": "Loft", "address": "1 Main St", "city": "Lowell", "state": "MA"}]}
    return run("tribe", feed=BASE + "api", horizon_days=14,
               pages={"api?start_date=2026-11-30&end_date=2026-12-28&per_page=100": {"events": [show]}})


def tribe_list():
    """Deduplicate a show repeated across two pages of the HTML calendar."""
    show = event("Lantern Duo", url=BASE + "lantern")
    encore = {**show, "startDate": "2026-12-20T15:00"}
    index = markup(show) + '<a class="tribe-events-c-nav__next" href="/next">Next</a>'
    return run("tribe-list", index, pages={"next": markup([show, encore])})


def assabet():
    """Combine a cancellation banner with the structured start and duration."""
    concert = event("Cello Hour", url=BASE + "cello", startDate="2026-12-19", doorTime="14:00", duration="PT3600S")
    return run("assabet", pages={
        "2026-december/": '<div class="calendar-month-name month-2026-12"></div>' + markup(concert)
        + '<div class="listing-event event"><h3><a href="/cello">Cancelled: Cello Hour</a></h3></div>',
        "2027-january/": '<div class="calendar-month-name month-2027-01"></div>',
        "2027-february/": '<div class="calendar-month-name month-2027-02"></div>',
    })


def library_calendar():
    """Skip a branch closure and use the physical address on the concert detail page."""
    return run("library-calendar", """
    <article class="node--view-mode-upcoming">
      <a class="lc-event__link" href="/event/closed">Closed</a>
      <a class="lc-event__link" href="/event/song">Song Circle</a>
    </article>""", pages={
        "event/closed": '<div class="node--type-lc-closing node--view-mode-full"></div>',
        "event/song": markup(event("Song Circle")) + """
        <div class="event-details__location"><div class="address">
          <span class="address-line1">West Branch</span><span class="address-line2">5 Main St</span>
          <span class="locality">Lowell</span><span class="administrative-area">MA</span>
        </div></div>""",
    })
