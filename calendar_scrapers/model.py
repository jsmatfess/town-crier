"""Common fields for a source listing and its venue."""

import re
import tomllib
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

EASTERN = ZoneInfo("America/New_York")
CENTRAL = ZoneInfo("America/Chicago")
STATE_CODES = {"MASSACHUSETTS": "MA", "NEW HAMPSHIRE": "NH", "ILLINOIS": "IL"}
STREET_NUMBER = r"\d+(?:[A-Za-z]\d*)?\s+"
SOURCE_CATEGORIES = ("Music", "Comedy", "Arts & culture", "Community", "Theater")
PRICE_LABELS = {
    "free": "Free", "paid": "Paid", "mixed": "Free and paid options",
    "donation": "Donation", "unknown": "Price unlisted",
}


def plain(value):
    if not value:
        return ""
    value = str(value)
    if "<" not in value and "&" not in value:
        return " ".join(value.split())
    soup = BeautifulSoup(value, "html.parser")
    for tag in soup(("script", "style")):
        tag.decompose()
    return " ".join(soup.get_text(" ", strip=True).split())


def words(text):
    text = unicodedata.normalize("NFKD", text.casefold())
    return " ".join(re.findall(r"[a-z0-9]+", "".join(c for c in text if not unicodedata.combining(c))))


NOTICE_HOLIDAY = (
    r"(?:(?:happy )?thanksgiving(?: day)?|(?:merry )?christmas(?: day| eve)?"
    r"|new year(?: s|s)?(?: day| eve(?: eve)?)?|martin luther king(?: jr)? day"
    r"|memorial day|labor day|independence day|juneteenth)"
)
NOTICE_CLOCK = r"(?:noon|midnight|\d{1,2}(?: \d{2})?(?: ?(?:[ap](?: ?m)?|noon))?)"
NOTICE_WINDOW = rf"{NOTICE_CLOCK}(?: (?:to )?{NOTICE_CLOCK})?"
NOTICE_REASON = (
    rf"(?:(?:the )?{NOTICE_HOLIDAY}(?: holiday)?|(?:the |federal state town )?holiday"
    r"|staff (?:training|meeting|(?:professional )?development)|(?:inclement )?weather"
    r"|snow|repairs|maintenance|renovations?|the day|the season|(?:a )?private event)"
)
NOTICE_VENUE = r"(?:librar(?:y|ies)|makerspace|children s room|museum|gallery|taproom|building|branches)"
NOTICE_SUBJECT = rf"(?:all |the )?(?:public )?{NOTICE_VENUE}"
NOTICE_CLOSED = (
    rf"(?:is |are |will be )?closed(?: (?:today|tomorrow|all day|to the public|(?:at |from |until |till )?{NOTICE_WINDOW}))?"
    rf"(?: (?:for |due to )?{NOTICE_REASON})?(?: until {NOTICE_CLOCK})?"
)
HOURS_NOTICE_TITLE = re.compile(
    rf"(?:{NOTICE_HOLIDAY} |(?:late|delayed) opening |staff (?:professional )?development )?"
    rf"(?:{NOTICE_SUBJECT} )?"
    r"(?:"
    rf"{NOTICE_CLOSED}"
    rf"|(?:early clos(?:e|ing|ure)|clos(?:e|es|ing) early|clos(?:e|es|ing) at {NOTICE_CLOCK})"
    rf"(?: (?:at )?{NOTICE_CLOCK}(?: closing time)?)?(?: today| tomorrow)?(?: (?:for )?{NOTICE_REASON})?"
    rf"|(?:re)?open(?:s|ing)? (?:early|late|(?:(?:regular|normal) hours )?(?:at |from |until )?{NOTICE_WINDOW}"
    rf"(?: closed {NOTICE_WINDOW})?)(?: today| tomorrow)?"
    rf"|(?:late|delayed) opening(?: at {NOTICE_CLOCK})?"
    rf"|(?:holiday|special|adjusted|reduced|{NOTICE_HOLIDAY}) hours(?: {NOTICE_WINDOW})?"
    rf"|(?:holiday|weather|emergency|temporary|{NOTICE_HOLIDAY}) (?:closing|closure)(?: 20\d{{2}})?"
    r")"
)
CLOSURE_DESCRIPTION = re.compile(rf"{NOTICE_SUBJECT} {NOTICE_CLOSED}")
HOLIDAY_NOTICE_TITLE = re.compile(NOTICE_HOLIDAY)
HOLIDAY_HOURS_DESCRIPTION = re.compile(
    rf"(?:(?:[a-z]+ ){{0,6}}{NOTICE_VENUE} (?:will be |is |are ))?"
    rf"(?:closed(?: (?:for|from|until|on|today|tomorrow|all day|{NOTICE_HOLIDAY})\b|$)"
    rf"|open (?:from )?{NOTICE_WINDOW}(?: (?:for|on|today|tomorrow)\b|$))"
)


def venue_hours_notice(title, description="", *, status="scheduled"):
    title = words(title)
    if HOURS_NOTICE_TITLE.fullmatch(title):
        return True
    if status != "scheduled" or not description:
        return False
    description = words(description)
    return bool(CLOSURE_DESCRIPTION.fullmatch(description) or (
        HOLIDAY_NOTICE_TITLE.fullmatch(title) and HOLIDAY_HOURS_DESCRIPTION.match(description)
    ))


def street_key(text):
    suffixes = {"street": "st", "road": "rd", "avenue": "ave", "drive": "dr", "place": "pl",
                "lane": "ln", "boulevard": "blvd", "court": "ct", "terrace": "ter", "route": "rt"}
    return " ".join(suffixes.get(word, word) for word in words(text).split())


def web_link(value):
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return ""
    parts = urlsplit(value)
    return value if parts.scheme in {"http", "https"} and parts.hostname and not parts.username else ""


def state_code(value):
    value = value.strip().upper()
    return STATE_CODES.get(value, value)


def venue_timezone(state):
    return CENTRAL if state_code(state) == "IL" else EASTERN


def local_parts(value, zone=EASTERN):
    """Return a local ISO date and a separate wall-clock time, if supplied."""
    if isinstance(value, str):
        value = date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)
    if isinstance(value, datetime):
        if value.tzinfo:
            value = value.astimezone(zone)
        return value.date().isoformat(), value.strftime("%H:%M")
    return value.isoformat(), ""


def last_event_day(start_date, end_date, end_time):
    """Assign an overnight finish through 4 a.m. to the preceding evening."""
    if end_date > start_date and end_time and end_time <= "04:00":
        return (date.fromisoformat(end_date) - timedelta(days=1)).isoformat()
    return end_date or start_date


def published_end_ms(event):
    """Return the actual finish in Unix milliseconds when the listing supplies one."""
    if event.get("status") in {"cancelled", "postponed"}:
        return None
    end_day = event.get("end_date") or event["start_date"]
    end_time = event.get("end_time")
    if not end_time or (end_day, end_time) <= (event["start_date"], event["start_time"]):
        return None
    wall_time = datetime.fromisoformat(f"{end_day}T{end_time}")
    # When clocks repeat, allow the later finish. A skipped time has no reliable finish.
    zone = venue_timezone(event.get("venue", {}).get("state", ""))
    stamp = wall_time.replace(tzinfo=zone, fold=1).timestamp()
    if datetime.fromtimestamp(stamp, zone).replace(tzinfo=None) == wall_time:
        return int(stamp * 1000)
    return None


THEATER_TOPICS = {"theater", "theatre", "live theater", "live theatre", "musical theater", "musical theatre", "staged reading"}
THEATER_TITLE = re.compile(
    r"\b(?:the musical|musical ghost story|(?:one[- ]act|stage|live radio) plays?|staged reading|"
    r"readers['’]? theat(?:er|re)|panto(?:mime)?|puppet (?:show|performance))\b", re.I,
)
THEATER_DESCRIPTION = re.compile(
    r"\b(?:theat(?:er|re) department (?:presents|production)|"
    r"(?:a|the|this|our) (?:live |new |original |staged )?(?:stage adaptation|stage play|play by|"
    r"theatrical production|(?:hit |stage )?musical (?:based on|by))|"
    r"(?:tony award[- ]winning|broadway) (?:hit |stage )?musical)\b", re.I,
)
NON_THEATER_TITLE = re.compile(
    r"\b(?:auditions?|rehearsals?|workshops?|classes|class|camp|training|storytime|"
    r"(?:movie|film|cinema) (?:night|screening|series|matinee|showing)|"
    r"(?:interactive|musical) movie|screenings?|on screen|live in hd|simulcast|broadcast|stand[ -]?up|"
    r"(?:music|musical) bingo|pre[- ]theat(?:er|re))\b|\b(?:cinema\b[^:]*|movies?|films?)\s*:", re.I,
)
MUSICAL_CREDITS = re.compile(r"\b(?:book by\b.*\b(?:music|lyrics|score) by|(?:music|lyrics|score) by\b.*\bbook by)\b", re.I)
SCREENING_DESCRIPTION = re.compile(
    r"\b(?:screening of|(?:film|movie) screening|(?:shown|screened) on the big screen|live in hd|filmed performance)\b", re.I,
)


def live_theater(title, description="", *, confirmed=False):
    if NON_THEATER_TITLE.search(title) or SCREENING_DESCRIPTION.search(description):
        return False
    return bool(confirmed or THEATER_TITLE.search(title) or THEATER_DESCRIPTION.search(description)
                or MUSICAL_CREDITS.search(description))


def category_for(title, hints="", default="Community", *, description=""):
    if live_theater(title, description, confirmed=default == "Theater"):
        return "Theater"
    if default == "Theater":
        default = "Arts & culture"
    text = f"{title} {hints}".casefold()
    if re.search(r"\b(comedy|comedian|stand[ -]?up|improv)\b", text):
        return "Comedy"
    if re.search(r"\b(?:music|musical) bingo\b", title, re.I):
        return "Community"
    if re.search(r"\b(concert|live music|jazz|orchestra|symphony|chorale|karaoke|dj set)\b", text):
        return "Music"
    if re.search(r"\b(exhibit(?:ion)?|theat(?:er|re)|art gallery|art show|ballet|film screening|sculpture)\b", text):
        return "Arts & culture"
    if re.search(r"\b(trivia|bingo|opinionation|food truck|market|class|workshop|gingerbread house)\b", title, re.I):
        return "Community"
    return default


def price_fields(label="", minimum=None, maximum=None):
    """Prices use integer cents and an independent display label."""
    label = plain(label)
    numbers = []
    for amount in (minimum, maximum):
        if amount is not None and amount != "":
            try:
                amount = Decimal(str(amount).replace(",", ""))
                if amount.is_finite() and 0 <= amount <= 100_000:
                    numbers.append(int(amount * 100))
            except InvalidOperation:
                pass
    if not numbers:
        numbers = [int(Decimal(match.replace(",", "")) * 100)
                   for match in re.findall(r"\$\s*(\d[\d,]*(?:\.\d{1,2})?)", label)]
    if re.search(r"\b(?:suggested donation|by donation|pay what you can)\b", label, re.I):
        return "donation", label, min(numbers, default=None), max(numbers, default=None)
    if numbers:
        low, high = min(numbers), max(numbers)
        kind = "free" if high == 0 else "mixed" if low == 0 else "paid"
        if not label:
            label = "Free" if high == 0 else f"${low / 100:g}"
            if high != low:
                label += f"–${high / 100:g}"
        return kind, label, low, high
    if re.fullmatch(r"(?:free(?: admission| event| with registration)?|no (?:charge|cover)|\$?0(?:\.00)?)\.?", label, re.I):
        return "free", label, 0, 0
    return "unknown", label, None, None


@dataclass(frozen=True)
class Venue:
    name: str = ""
    street: str = ""
    town: str = ""
    state: str = "MA"
    lat: float | None = None
    lon: float | None = None

    @property
    def key(self):
        return "|".join((street_key(self.street) or words(self.name), words(self.town), self.state.upper()))


@dataclass(frozen=True)
class Listing:
    key: str
    title: str
    url: str
    start_date: str
    venue: Venue
    start_time: str = ""
    end_date: str = ""
    end_time: str = ""
    description: str = ""
    category: str = "Community"
    ticket_url: str = ""
    price_kind: str = "unknown"
    price_text: str = ""
    price_min: int | None = None
    price_max: int | None = None
    status: str = "scheduled"
    doors: str = ""
    age: str = ""
    supplemental: bool = False

    @property
    def last_day(self):
        return last_event_day(self.start_date, self.end_date, self.end_time)

    def __post_init__(self):
        start = date.fromisoformat(self.start_date)
        if self.end_date and date.fromisoformat(self.end_date) < start:
            raise ValueError("Listing ends before it starts")
        for when in (self.start_time, self.end_time):
            if when and time.fromisoformat(when).strftime("%H:%M") != when:
                raise ValueError("Listing time must be HH:MM")
        if not self.key or not self.title or not web_link(self.url):
            raise ValueError("Listing needs an identity, title and public URL")
        if self.category not in SOURCE_CATEGORIES or self.price_kind not in PRICE_LABELS:
            raise ValueError("Invalid listing category or price type")
        if self.status not in {"scheduled", "cancelled", "postponed", "sold out"}:
            raise ValueError("Invalid listing status")


@dataclass(frozen=True)
class ScheduledListing:
    title: str
    start: date
    end: date | None = None
    url: str = ""
    ticket: str = ""
    price: str = ""
    description: str = ""
    status: str = "scheduled"
    venue: str = ""
    page_digest: str = ""

    def __post_init__(self):
        if (not self.title.strip() or not isinstance(self.start, date)
                or (self.end is not None and not isinstance(self.end, date))
                or (self.page_digest and not re.fullmatch(r"[a-f0-9]{64}", self.page_digest))
                or any(value and not web_link(value) for value in (self.url, self.ticket))):
            raise ValueError("Invalid verified schedule entry")


@dataclass(frozen=True)
class ListingDetails:
    title: str
    start: date
    price: str = ""
    ticket: str = ""
    previous_title: str = ""
    description: str = ""

    def matches(self, listing):
        return self.title == listing.title and local_parts(self.start) == (listing.start_date, listing.start_time)

    def __post_init__(self):
        if (not isinstance(self.start, date) or not self.title.strip()
                or not (self.price or self.ticket or self.previous_title or self.description) or (self.ticket and not web_link(self.ticket))):
            raise ValueError("Invalid listing details")


@dataclass(frozen=True)
class Source:
    id: str
    name: str
    url: str
    adapter: str
    feed: str = ""
    category: str = "Community"
    official: bool = True
    venue: Venue = field(default_factory=Venue)
    area: str = ""
    listing_links: str = ""
    closures: tuple[str, ...] = ()
    schedule: tuple[ScheduledListing, ...] = ()
    venues: dict[str, Venue] = field(default_factory=dict)
    exclude_titles: tuple[str, ...] = ()
    exclude_weekly: dict[str, int] = field(default_factory=dict)
    horizon_days: int = 366
    include_titles: tuple[str, ...] = ()
    group_venues: bool = False
    ticket_prefix: str = ""
    public_programs: dict[str, tuple[str, ...]] = field(default_factory=dict)
    exclude_on: dict[str, tuple[str, ...]] = field(default_factory=dict)
    event_pages: tuple[str, ...] = ()
    details: dict[str, ListingDetails] = field(default_factory=dict)


def listing_route(url):
    parts = urlsplit(url)
    return (parts.hostname or "").lower().removeprefix("www."), parts.path.rstrip("/")


def public_program(listing):
    """Check restrictions after fetching details, including on cached listings."""
    if not listing.start_time or listing.status != "scheduled":
        return False
    if re.search(r"^(?:no |cancel|postpone)|\b(?:rehearsal|closed|zoom|virtual|private|waitlisted)\b",
                 words(listing.title)):
        return False
    # A registration for a multi-session class is useful only on its first date.
    if "multisession" in words(listing.title):
        first = re.search(r"start date (\d{1,2}) (\d{1,2})\b", words(listing.title))
        day = date.fromisoformat(listing.start_date)
        if not first or (int(first[1]), int(first[2])) != (day.month, day.day):
            return False
    return not re.search(r"\b(?:private event|private party|invite only|invitation only|by invitation|"
                         r"members? only|staff only|not open to the public|sold out|registration closed|"
                         r"waitlist only|online only|cancell?ed|postponed)\b",
                         words(listing.title + " " + listing.description))


def source_listing_filter(source):
    if not (source.public_programs or source.include_titles or source.exclude_titles
            or source.exclude_weekly or source.exclude_on):
        return None
    included = set(map(words, source.include_titles))
    excluded = set(map(words, source.exclude_titles))
    dated = {(day, words(title)) for day, titles in source.exclude_on.items() for title in titles}
    weekly = {listing_route(url): weekday for url, weekday in source.exclude_weekly.items()}

    programs = {site: tuple(f" {words(p)} " for p in phrases) for site, phrases in source.public_programs.items()}
    candidates = {phrase for phrases in programs.values() for phrase in phrases}

    def accepts(title, url, start_date, listing=None):
        key = words(title)
        if key in excluded or (start_date, key) in dated or (included and key not in included):
            return False
        if programs:
            # Before detail retrieval only the title is known. A complete listing
            # must match a program reviewed at its own address.
            phrases = candidates if listing is None else programs.get(listing.venue.key, ())
            if not any(phrase in f" {key} " for phrase in phrases) or (listing and not public_program(listing)):
                return False
        if not weekly:
            return True
        host, path = listing_route(url)
        weekday = weekly.get((host, path))
        if weekday is None:
            series, _, suffix = path.rpartition("/")
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", suffix):
                weekday = weekly.get((host, series))
        if weekday is None:
            return True
        try:
            return date.fromisoformat(start_date).weekday() != weekday
        except ValueError:
            return True

    return accepts


def scheduled_listings(rows):
    for row in rows:
        if "starts" not in row:
            yield ScheduledListing(**row)
            continue
        fields = row.copy()
        starts = fields.pop("starts")
        if not isinstance(starts, list) or not starts or "start" in fields or "end" in fields:
            raise ValueError("A shared schedule needs individual starts without a common end")
        for start in starts:
            yield ScheduledListing(start=start, **fields)


def read_sources(path):
    return parse_sources(Path(path).read_text(encoding="utf-8"))


def parse_sources(text):
    rows = tomllib.loads(text)["source"]
    result = {}
    for record in rows:
        record["venue"] = Venue(**record.get("venue", {}))
        record["closures"] = tuple(record.get("closures", ()))
        record["exclude_titles"] = tuple(record.get("exclude_titles", ()))
        record["include_titles"] = tuple(record.get("include_titles", ()))
        if "public_programs" in record and not (isinstance(record["public_programs"], dict) and record["public_programs"]):
            raise ValueError("Expected public programs by venue")
        for site, phrases in record.get("public_programs", {}).items():
            if (not re.fullmatch(r"[^|]+[|][^|]+[|][A-Z]{2}", site) or not isinstance(phrases, list)
                    or not phrases or not all(isinstance(p, str) and words(p) for p in phrases)):
                raise ValueError(f"Invalid public programs for {site!r}")
            record["public_programs"][site] = tuple(phrases)
        record["schedule"] = tuple(scheduled_listings(record.get("schedule", ())))
        record["venues"] = {words(label): Venue(**venue) for label, venue in record.get("venues", {}).items()}
        for day, titles in record.get("exclude_on", {}).items():
            if (date.fromisoformat(day).isoformat() != day or not isinstance(titles, list)
                    or not titles or not all(isinstance(title, str) and words(title) for title in titles)):
                raise ValueError(f"Invalid calendar exclusions for {day!r}")
            record["exclude_on"][day] = tuple(titles)
        record["event_pages"] = tuple(record.get("event_pages", ()))
        if any(not web_link(page) or urlsplit(page).hostname != urlsplit(record["url"]).hostname
               for page in record["event_pages"]):
            raise ValueError("Invalid event page")
        record["details"] = {key: ListingDetails(**row) for key, row in record.get("details", {}).items()}
        source = Source(**record)
        if (not re.fullmatch(r"[a-z0-9-]+", source.id) or source.id in result or not source.name
                or not web_link(source.url) or (source.feed and not web_link(source.feed))
                or (source.ticket_prefix and not web_link(source.ticket_prefix))
                or any(not web_link(url) or type(weekday) is not int or not 0 <= weekday <= 6
                       for url, weekday in source.exclude_weekly.items())
                or source.category not in SOURCE_CATEGORIES
                or (source.schedule and source.adapter not in {"dated-schedule", "fareharbor", "on-the-stage", "shopify-workshops"})
                or type(source.group_venues) is not bool
                or type(source.horizon_days) is not int or not 1 <= source.horizon_days <= 366
                or any(item.venue and words(item.venue) not in source.venues for item in source.schedule)):
            raise ValueError(f"Invalid or duplicate source {source.id!r}")
        result[source.id] = source
    return result
