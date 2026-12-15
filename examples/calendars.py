"""iCalendar variants, public program feeds and manually verified dates."""

from datetime import datetime

from town_crier import Venue
from town_crier.model import ScheduledListing

from .fixtures import BASE, HALL, run
from .structured import event, markup


def feed(title, location="River Room", extra=""):
    return f"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:42
SUMMARY:{title}
LOCATION:{location}
DTSTART:20261220T010000Z
DTEND:20261220T030000Z
{extra}END:VEVENT
END:VCALENDAR
"""


def ical():
    """Expand weekly sets but skip the holiday exception."""
    return run("ical", feed("Songwriters", extra="RRULE:FREQ=WEEKLY;COUNT=3\nEXDATE:20261227T010000Z\n"))


def mapped_ical():
    """Map a publisher's abbreviated location to a known venue."""
    return run("mapped-ical", feed("Brass Ensemble", "RR"), venues={"rr": HALL})


def civicplus():
    """Recover the individual notice from the description using its calendar UID."""
    notice = f"URL:{BASE}subscribe\nDESCRIPTION:Free concert {BASE}calendar.aspx?EID=42\n"
    return run("civicplus", feed("Town Band Cancelled", extra=notice), venues={"river room": HALL})


def libcal():
    """Attach a room-only location to the library's street address."""
    return run("libcal", feed("Mandolin Circle", "Listening Loft"))


def communico():
    """Split the building and room and use the numeric UID as an event link."""
    return run("communico", feed("Guitar Exchange", "River Room - Lower Stage"))


def meetup():
    """Match the UTC calendar start to a local start on a separate venue page."""
    detail = event("Jam Night", location={"name": "East Hall", "address": "3 Main St, Salem, MA"})
    return run("meetup", feed("Jam Night", extra=f"URL:{BASE}123/\n"), pages={"123/": markup(detail)})


def salem_community():
    """Read the individual calendar download only for the music category."""
    return run("salem-community", """
    <article class="event-card"><a class="category-link" href="/categories/art">Art</a></article>
    <article class="event-card">
      <a class="category-link" href="/categories/music">Music</a>
      <div class="event-title"><a href="/keys">Keys</a></div>
      <span class="venue-link">River Room</span>
      <a download href="/keys/calendar.ics">Download</a>
    </article>""", pages={"keys/calendar.ics": feed("Keys", "1 Main St, Lowell, MA")})


def dated_schedule():
    """Enter two verified performances directly when there is no machine-readable feed."""
    return run("dated-schedule", schedule=(
        ScheduledListing("December Quartet", datetime(2026, 12, 19, 15), price="$10"),
        ScheduledListing("December Quartet", datetime(2026, 12, 19, 20), status="sold out"),
    ))


def public_campus():
    """Keep the public recital in a known room and skip its cancelled repeat."""
    recital = {
        "title": "Student Recital", "location_name": "Arts", "room_number": "101", "localist_url": BASE + "recital",
        "status": "live", "publish_status": "published", "private": False, "rejected": False,
        "show_in_listings": True, "experience": "inperson", "filters": {"event_audience": [{"name": "Public"}]},
        "event_instances": [
            {"event_instance": {"all_day": False, "start": "2026-12-19T15:00", "end": "2026-12-19T16:00"}},
            {"event_instance": {"all_day": False, "cancelled": True, "start": "2026-12-20T15:00"}},
        ],
    }
    return run("public-campus", venues={"arts 101": HALL}, horizon_days=7, pages={
        "api/2/events?start=2026-12-14&end=2026-12-20&pp=100&page=1":
            {"events": [{"event": recital}], "page": {"next_page": None}},
    })


def unh_home_games():
    """Use the season heading to resolve a January home date and skip an away game."""
    return run("unh-home-games", """
    <title>2026-27 Women's Hockey Schedule</title>
    <div class="s-game-card"><span class="s-stamp__text">at</span></div>
    <div class="s-game-card">
      <span class="s-stamp__text">vs</span>
      <div class="s-game-card__header__team-event-info">Durham, N.H. Ice Hall</div>
      <a data-test-id="team-opponent-link">Owls</a>
      <div class="s-game-card__header__game-score-time">Jan 2 (Sat) 2 PM</div>
    </div>""", category="Community", venues={"rink": Venue("Ice Hall", "1 Main St", "Durham", "NH")})


def school_concert():
    """Extract a concert from an explicitly public announcement and skip a draft."""
    post = {
        "title": {"rendered": "Annual WCS Christmas Concert"}, "status": "publish", "link": BASE + "concert",
        "content": {"protected": False, "rendered": """
        Free and open to the public. WHEN: December 19, 2026 TIME: 7:00 PM
        WHERE: Valley Chapel | 14 Hunter Rd. | Uxbridge, MA"""},
    }
    return run("school-concert", feed=BASE + "posts", pages={"posts": [{**post, "status": "draft"}, post]},
               venues={"valley chapel": Venue("Valley Chapel", "14 Hunter Rd", "Uxbridge")})
