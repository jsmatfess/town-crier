"""Live music calendars, room schedules and ticketing platforms."""

from urllib.parse import urlencode

from town_crier import Venue

from .fixtures import BASE, HALL, run


def squarespace_events():
    """Convert the Google export link from UTC to a local set spanning midnight."""
    return run("squarespace-events", """
    <div class="eventlist"><article class="eventlist-event">
      <h2 class="eventlist-title"><a href="/night">Night Train (Copy)</a></h2>
      <a class="eventlist-meta-export-google" href="?dates=20261220T033000Z/20261220T060000Z"></a>
      <p class="eventlist-description">No cover</p>
    </article></div>""")


def musicidb():
    """Build a double bill from artist tiles and read the age limit and cover."""
    return run("musicidb", feed=BASE + "widget", pages={"widget": """
    <li class="listEvent" id="event-81">
      <h3 class="date">Sat Dec 19 2026</h3>
      <h3 class="titleofevent">
        <span class="artistInfoTile"><h3>Juniper Field</h3></span>
        <span class="artistInfoTile"><h3>Paper Maps</h3></span>
      </h3>
      <div class="eventLogistics">8 pm • 21+ • Door: $12</div>
      <a class="ticketsLink" href="/tickets/81">Tickets</a>
    </li>"""})


def rhp():
    """Keep separate doors, showtimes, ticket links and availability for each set."""
    slots = "".join(f"""
    <div class="rhp-event-series-individual">
      <span class="rhp-event-series-date">December 19, 2026</span>
      <span class="rhp-event-series-time">Doors: {doors} PM | Show: {show} PM</span>
      <a class="rhp-event-series-dates-cta" href="/ticket/p/{show}">{status}</a>
    </div>""" for doors, show, status in [(5, 6, "Sold Out"), (8, 9, "Buy tickets")])
    return run("rhp", '<a class="url" href="/category/series/soul">Soul Revue</a>',
               pages={"category/series/soul": "<h1>Soul Revue</h1>" + slots})


def taffeta():
    """Split doors from showtime and find the ticket iframe on a detail page."""
    return run("taffeta", '<div class="uui-layout88_item"><a href="/shows/echo">Echo</a></div>',
               pages={"shows/echo": """
    <main><h1>Echo Park</h1>18+
      <div class="uui-event_time-wrapper">December 19, 2026</div>
      <div class="uui-event_time-wrapper">Doors: 7 pm Show: 8:30 pm</div>
      <div class="confirm-description">Tickets: $16</div>
      <iframe src="https://tickets.example.org/opendate.io/confirms/42"></iframe>
    </main>"""})


def the_cut():
    """Count a repeated date once and distinguish admission tiers from a door charge."""
    field = '<div><img alt="Event Date and Time Icon">Saturday, December 19, 2026 at 8 PM</div>'
    return run("the-cut", '<a href="/pages/events/brass">Brass</a>', pages={"pages/events/brass": f"""
    <title>Night Brass – The Cut</title><main>{field}{field}
    Doors: 7 PM. All ages. GA Standing: $15 Reserved Seating: $25 Price at the Door: $30
    </main>"""})


def axs_events():
    """Ignore private events and preserve the ticket office's postponement."""
    show = {
        "eventId": 93, "publishStatus": 1, "title": {"eventTitleText": "Copper Strings"},
        "venue": {"title": HALL.name, "address": HALL.street, "city": HALL.town, "state": HALL.state},
        "eventDateTimeISO": "2026-12-19T20:00:00-05:00", "doorDateTime": "2026-12-19T19:00:00-05:00",
        "ticketing": {"url": BASE + "buy", "eventUrl": BASE + "show", "status": "Postponed"},
        "age": "All ages", "ticketPrice": "$20",
    }
    return run("axs-events", feed=BASE + "api", pages={"api": {"events": [{"private": True}, show]}})


def modern_events_calendar():
    """Match the occurrence query to the day cell and roll the end past midnight."""
    return run("modern-events-calendar", """
    <div data-mec-cell="20261219"><article class="mec-event-article">
      <h3 class="mec-event-title"><a href="/dj?occurrence=2026-12-19">Vinyl Night</a></h3>
      <span class="mec-event-time">10 pm – 1 am</span>
    </article></div>""")


def mec_library():
    """Pick the linked tooltip even if another set's time appears first."""
    return run("mec-library", """
    <div data-mec-cell="20261219">
      <a class="mec-monthly-tooltip" href="/folk" data-tooltip-content="#folk">
        <span class="mec-event-title">Folk Session</span></a>
      <div id="other"><span class="mec-tooltip-event-time">2 pm</span></div>
      <div id="folk"><span class="mec-tooltip-event-time">8 pm - 10 pm</span></div>
    </div>""")


def spothopper():
    """Join two grid dates to one series card without guessing a third date."""
    grid = "".join(f"""
    <div class="day-card" data-date="2026-12-{day}">
      <div class="calendar-day-event" data-event-id="open">
        <span class="ev-title">Open Mic</span><span class="ev-time">7–9 pm</span>
      </div>
    </div>""" for day in (15, 29))
    return run("spothopper", grid + """
    <div class="event-calendar-card" id="open"><p class="event-info-text">No cover</p></div>""")


def burren():
    """Associate the room with the last date header and split a double bill."""
    return run("burren", """
    <table><tr><td class="HEADER">Saturday December 19</td></tr>
    <tr><td><table><tr><td class="Room">Back Room</td></tr></table>
    <span class="BAND">Reed Trio</span><span class="Time">6 pm &amp; 9 pm</span>
    </td></tr></table>""", venues={"back room": Venue("Back Room", HALL.street, HALL.town)})


def dewey_hall():
    """Infer the year from the weekday and ignore a private booking."""
    def card(title):
        return f"""<div class="overlay-cms"><a class="event-title-mobile" href="/dance">{title}</a>
        <div class="date-time-box-mobile"><b>Saturday</b><b>January 2</b><b>7–9pm</b></div></div>"""

    return run("dewey-hall", card("Private party") + card("Contra Dance"))


def capitol_center():
    """Select the correct hall and keep the information and purchase URLs distinct."""
    return run("capitol-center", """
    <article class="event-card">
      <div class="event-card__overlay-date">Dec 19, 2026 | 8:00 PM</div>
      <div class="event-card__overlay-venue">River Room</div>
      <div class="event-card__overlay-title">Glass Quartet</div>
      <a class="event-card__overlay-button--secondary" href="/quartet">Details</a>
      <a class="event-card__overlay-button--primary" href="/tickets">Buy</a>
    </article>""", venues={"river room": HALL})


def great_american_beer_hall():
    """Read a free show and its door time from a table cell."""
    return run("great-american-beer-hall", """
    <table><tr><td><time datetime="2026-12-19"></time>
      <a data-event-type="entertainment" href="/duo">
        <div class="event-calendar-slot"><strong>Lake Duo</strong><span>Doors 6 pm · Show 7 pm</span></div>
        <div class="event-calendar-admission">Free Entry</div>
      </a>
    </td></tr></table>""")


def on_the_stage():
    """Read individual starts embedded in the box office's JavaScript."""
    return run("on-the-stage", '<h1>Buy Tickets</h1><a href="/show/revue/tickets">Revue</a>',
               feed=BASE, pages={"show/revue/tickets": """
    <script>const sales = {eventList: [
      {"artix_event_id": 10, "title": "Revue", "date": "Sat. December 19th 2026, 02:00 PM"},
      {"artix_event_id": 11, "title": "Revue", "date": "Sat. December 19th 2026, 07:30 PM"}
    ]}</script>"""})


def north_shore_music_theatre():
    """Follow a box office section and match column names to performance data."""
    article = "00000000-0000-0000-0000-000000000001"
    query = urlencode({"doWork::WScontent::loadArticle": "Load",
                       "BOparam::WScontent::loadArticle::article_id": article})
    return run("north-shore-music-theatre",
               f'searchNames: ["name","id"], searchResults: [["MUSICALS","{article}"]]',
               feed=BASE, pages={"?" + query: """
    searchNames: ["id","object_type","data1","start_date","min_price","sales_status","availability_num"],
    searchResults: [["12","P","Night Ferry","12-19-2026 08:00 PM","$35","S","0"]]"""})
