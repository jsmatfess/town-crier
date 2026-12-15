"""Build normalized listings from the dates and details supplied by publishers."""

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from .http import get
from .model import (STATE_CODES, STREET_NUMBER, Listing, Venue, category_for, local_parts, plain, price_fields, state_code,
                    venue_timezone, web_link)

ADDRESS_STATES = "|".join((*STATE_CODES, *STATE_CODES.values()))


@dataclass(frozen=True)
class Snapshot:
    listings: tuple[Listing, ...]
    through: date | None = None
    unverified_keys: tuple[str, ...] = ()
    withdrawn_keys: tuple[str, ...] = ()
    withdrawn_booking_ids: tuple[str, ...] = ()
    booking_aliases: tuple[tuple[str, str], ...] = ()


def eventbrite_booking_id(url):
    if not isinstance(url, str):
        return ""
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme in {"http", "https"} and parts.hostname in {"eventbrite.com", "www.eventbrite.com"}:
        if match := re.fullmatch(r"/e/(?:[^/]+-)?(\d+)/?", parts.path):
            return match[1]
    return ""


def registration_parameters(parts):
    tracking = {"fbclid", "gclid"}
    if parts.hostname in {"www.eventbrite.com", "eventbrite.com"}:
        tracking.add("aff")
    return [(name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True)
            if name.lower() not in tracking and not name.lower().startswith("utm_")]


def eventbrite_registration_url(url):
    if not (booking_id := eventbrite_booking_id(url)):
        return ""
    parts = urlsplit(url)
    return urlunsplit(("https", "www.eventbrite.com", f"/e/{booking_id}",
                       urlencode(registration_parameters(parts)), parts.fragment))


def dated_snapshot(entries, today):
    entries = tuple(entries)
    through = max((date.fromisoformat(entry.start_date) for entry in entries), default=today)
    return Snapshot(entries, max(today, through))


def read_details(base, links, read):
    host = urlsplit(base).hostname
    urls = dict.fromkeys(urljoin(base, href) for href in links)
    urls = [url for url in urls if web_link(url) and urlsplit(url).hostname == host]
    if not urls or len(urls) > 160:
        raise ValueError(f"Unexpected number of event links: {len(urls)}")
    return [(url, read(url)) for url in urls]


def html(url):
    return BeautifulSoup(get(url).decode("utf-8", errors="replace"), "html.parser")


def text(node, selector):
    child = node.select_one(selector)
    return child.get_text(" ", strip=True) if child else ""


def link(node, selector, base):
    child = node.select_one(selector)
    return web_link(urljoin(base, child.get("href", ""))) if child else ""


def status_title(title):
    marked = re.fullmatch(r"\*{2,3}cancell?ed\*{2,3}\s*(.+)", title, re.I)
    suffix = re.fullmatch(r"(.+?)\s*[-–—]\s*cancell?ed", title, re.I)
    if marker := marked or suffix:
        return "cancelled", marker[1].strip()
    prefix = re.match(r"^(cancell?ed|postponed|sold out)\b[\s:›|\-–—!]*", title, re.I)
    if not prefix:
        return "scheduled", title
    state = prefix[1].casefold()
    return ("cancelled" if state.startswith("cancel") else state), title[prefix.end():] or title


def place(name, address, fallback=Venue(), lat=None, lon=None):
    name, address = plain(name), plain(address)
    address = address.replace("&nbsp;", " ")
    # A street may contain a state name before the actual town and state.
    for match in re.finditer(rf",\s*([\w .'-]+?),?\s+({ADDRESS_STATES})\b", address, re.I):
        street = re.search(rf"(?:^|,|@)\s*({STREET_NUMBER}[^,@]+)", address[:match.start()])
        if not street:
            continue
        town, state = match.groups()
        return Venue(name or fallback.name, street[1].rstrip(" ."), town.strip(" ,"), state_code(state), lat, lon)
    if not address or address.casefold() == name.casefold():
        return replace(fallback, name=name or fallback.name,
                       lat=lat if lat is not None else fallback.lat, lon=lon if lon is not None else fallback.lon)
    return Venue(name or fallback.name, address if re.match(STREET_NUMBER, address) else "",
                 fallback.town, fallback.state, lat, lon)


def record(source, key, url, title, start, *, venue=None, end=None, description="", hints="", price="",
           minimum=None, maximum=None, ticket="", status="scheduled", doors="", age="", category=None):
    title = plain(title)
    title_status, title = status_title(title)
    venue = venue or source.venue
    zone = venue_timezone(venue.state)
    start_date, start_time = local_parts(start, zone)
    end_date, end_time = local_parts(end, zone) if end else ("", "")
    kind, label, low, high = price_fields(price, minimum, maximum)
    description = plain(description)[:4500]
    return Listing(str(key), title, url, start_date, venue, start_time, end_date, end_time,
                   description, category or category_for(title, hints, source.category, description=description),
                   web_link(ticket),
                   kind, label, low, high, status if status != "scheduled" else title_status, doors, age)


def online_only(title, location):
    return bool(re.match(r"\s*(?:\[?virtual\b|online\b|zoom\b)", title, re.I) or
                re.search(r"\b(?:zoom|virtual|online only|remote only)\b", location, re.I))


def date_on_page(label, today):
    if full := re.search(r"([A-Za-z]+)\s+(\d{1,2}),\s+(20\d{2})\b", label):
        month, day, year = full.groups()
        return datetime.strptime(f"{month[:3]} {day} {year}", "%b %d %Y").date()
    if not (part := re.search(r"([A-Za-z]{3,9})\s+(\d{1,2})\b", label)):
        raise ValueError(f"Missing calendar date in {label[:70]!r}")
    month = list(calendar.month_abbr).index(part[1][:3].title())
    weekday = label[:3].title()
    earliest = today - timedelta(days=28)
    for year in range(earliest.year, today.year + 3):
        try:
            candidate = date(year, month, int(part[2]))
        except ValueError:
            continue
        if candidate >= earliest and (weekday not in calendar.day_abbr or calendar.day_abbr[candidate.weekday()] == weekday):
            return candidate
    raise ValueError(f"Calendar date has no matching year: {label[:70]!r}")


def clock_time(label):
    match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\b", label, re.I)
    if not match:
        return ""
    hour, minute = int(match[1]), int(match[2] or 0)
    if not 1 <= hour <= 12 or not 0 <= minute < 60:
        raise ValueError("Invalid clock time")
    return f"{hour % 12 + (12 if match[3].lower() == 'p' else 0):02d}:{minute:02d}"


def at(day, label):
    clock = clock_time(label)
    return f"{day.isoformat()}T{clock}" if clock else day.isoformat()


def visible_price(description):
    if match := re.search(r"\b(?:free admission|free with registration|no cover|suggested donation)\b(?:\s*[:–-]?\s*\$[\d.]+)?", description, re.I):
        return match[0]
    if match := re.search(r"(?:tickets?(?: start(?:ing)? at| are| from)?|admission|price|cost|cover)\s*:?\s*(\$\s*\d[\d,]*(?:\.\d{2})?(?:\s*[-–]\s*\$\s*\d[\d,]*(?:\.\d{2})?)?)", description, re.I):
        return match[1]
    return ""


def workshop_times(day, label):
    start_label, *end_labels = re.split(r"\s*(?:[-–—]|\bto\b)\s*", label, maxsplit=1, flags=re.I)
    end_label = end_labels[0] if end_labels else ""
    start, end = clock_time(start_label), clock_time(end_label)
    if not start and end and re.fullmatch(r"\d{1,2}(?::\d{2})?", start_label):
        start = clock_time(start_label + ("am" if end < "12:00" else "pm"))
        if start >= end:
            hour, minute = map(int, start.split(":"))
            start = f"{(hour + 12) % 24:02d}:{minute:02d}"
    if not start:
        return None, None
    end_day = day + timedelta(days=1) if end and end < start else day
    return f"{day.isoformat()}T{start}", f"{end_day.isoformat()}T{end}" if end else None
