"""Public class listings whose publishers expose individual sessions."""

import hashlib
import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from http.cookiejar import CookieJar
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit
from urllib.request import HTTPCookieProcessor

from bs4 import BeautifulSoup

from . import http
from .feed_common import (Snapshot, clock_time, date_on_page, dated_snapshot, html, link, online_only, place,
                          read_details, record, text, workshop_times)
from .model import Venue, local_parts, plain, web_link, words


def schedule_entry(source, url, title, start, **fields):
    listing = record(source, url, url, title, start, **fields)
    key = f"{url}#{listing.start_date}T{listing.start_time}:{listing.venue.key}:{words(listing.title)}"
    return replace(listing, key=key)


def event_page_digest(url):
    """Detect changes to a reviewed event page without retaining its raw HTML."""
    pages = []

    def capture(_url, status, headers, body):
        if status == 200 and "html" in headers.get("Content-Type", "").lower():
            pages.append(BeautifulSoup(body, "html.parser").get_text(" ", strip=True))

    http.public_document(url, capture)
    if not pages or not pages[0]:
        raise ValueError("A one-off event needs a readable publisher HTML page")
    return hashlib.sha256(" ".join(pages[0].split()).encode()).hexdigest()


def dated_schedule(source, today):
    for item in source.schedule:
        if item.page_digest:
            end = item.end or item.start
            day = end.date() if isinstance(end, datetime) else end
            if day >= today and event_page_digest(item.url or source.url) != item.page_digest:
                raise ValueError("The one-off publisher page changed. Recheck date, venue and cancellation status.")

    entries = (schedule_entry(source, item.url or source.url, item.title, item.start, end=item.end,
                              ticket=item.ticket, price=item.price, description=item.description, status=item.status,
                              venue=source.venues.get(words(item.venue)))
               for item in source.schedule)
    return Snapshot(tuple(entries))


def verify_chester_schedule(listings, today):
    """Check the dated church pages during verification without fetching them every collection."""
    if any(e.start_date >= today.isoformat() and "ASL page" in e.description for e in listings):
        # The church describes the ministry without promising an interpreter at every service.
        access = html("https://fbcchester.net/about/asl/")
        if "in-person American Sign Language (ASL) interpretation" not in access.get_text(" ", strip=True):
            raise ValueError("Could not confirm Chester's ASL information")
    for event in listings:
        if event.start_date < today.isoformat():
            continue
        page = html(event.url)
        # The first date on the page is the next occurrence, often a week later.
        day = text(page, ".mec-single-event-date .mec-start-date-label")
        times = text(page, ".mec-single-event-time dd").split(" - ")
        if (day != date.fromisoformat(event.start_date).strftime("%b %d %Y")
                or [clock_time(t) for t in times] != [event.start_time, event.end_time]):
            raise ValueError(f"Chester schedule disagrees with {event.url}")


def daxko_search(feed, opener):
    endpoint = urlsplit(feed)
    catalog = endpoint._replace(query="", fragment="").geturl()
    if (endpoint.scheme != "https" or not re.fullmatch(r"(?:ops\d+\.)?operations\.daxko\.com", endpoint.netloc)
            or not re.fullmatch(r"/Online/\d+/ProgramsV2/Search\.mvc", endpoint.path)):
        raise ValueError("Daxko needs a public program search URL")

    # Daxko creates an anonymous session before returning the search results.
    http.get(urljoin(catalog, "Home.mvc"), opener=opener)
    doc = BeautifulSoup(http.get(feed, opener=opener), "html.parser")
    count = re.fullmatch(r"(\d+) results? found\.", text(doc, "#results > p"))
    if not count or int(count[1]) > 160:
        raise ValueError("Daxko returned an invalid or excessively broad search")
    cards = doc.select("#offerings > li.programResults__list-item")
    cursor = doc.select_one("#after").get("value") if doc.select_one("#load-more") else None
    seen = set()
    while cursor:
        if cursor in seen or len(seen) >= 8:
            raise ValueError("Daxko repeated search results")
        seen.add(cursor)
        url = f"{catalog}/next_page?{urlencode({'after': cursor})}"
        body, redirect = http.read_page(url, 15, 2 * 1024 * 1024, opener=opener, data=endpoint.query.encode())
        if redirect:
            raise ValueError("Daxko redirected a search page")
        result = json.loads(body)
        cards.extend(BeautifulSoup(result["offerings"], "html.parser").select("li.programResults__list-item"))
        cursor = result["after"]
    if len(cards) != int(count[1]):
        raise ValueError("Daxko returned fewer or more offerings than reported")
    return urljoin(catalog, "OfferingDetails.mvc"), cards


def daxko_listing(source, doc, key, url, first, last):
    title = text(doc, "h1.page-title")
    if not title or not doc.select_one(f'input#offering-id[value="{key}"]'):
        raise ValueError("Daxko returned the wrong offering detail")
    nonmember = next((tag.parent for tag in doc.select(".programDetail__registration-group-headline")
                      if words(tag.get_text(" ", strip=True)) in {"non member", "nonmember"}), None)
    if nonmember is None:
        return None
    time_label = text(doc, ".programDetail__date-time").partition(" @ ")[2].partition(" (")[0]
    start, end = workshop_times(first, time_label)
    location = doc.select_one(".programDetail__location")
    lines = [plain(s) for s in location.find_all(string=True, recursive=False) if s.strip()] if location else []
    if not start or not lines:
        raise ValueError(f"Daxko offering {key} is missing its time or location")
    if online_only(title, lines[0]):
        return None
    name, *address = lines
    fallback = source.venues.get(words(name), Venue())
    if words(name) == words(source.venue.name):
        fallback = source.venue
    venue = place(name, ", ".join(address), fallback)
    if not venue.town or not venue.street:
        raise ValueError(f"Daxko offering {key} is missing its venue address")

    description = doc.select_one(".programDetail__description")
    description = " ".join(list(description.stripped_strings)[1:]) if description else ""
    # A new enrollment can reuse an exception from an older course's description.
    if exception := re.search(r"\bNo class on ([A-Z][a-z]+ \d{1,2})(?:st|nd|rd|th)?\.", description):
        try:
            in_range = first <= date_on_page(exception[1], first) <= last
        except ValueError:
            in_range = True
        if not in_range:
            description = description[:exception.start()] + description[exception.end():]
    segment_dates = []
    segment_prices = []
    for row in doc.select(".programDetail__table-row"):
        dates = text(row, ".programDetail__table-cell--dates")
        if match := re.fullmatch(r"(\d{1,2}/\d{1,2}/\d{4}) - \1", dates):
            day = datetime.strptime(match[1], "%m/%d/%Y").date()
            segment_dates.append(day.strftime("%b %-d"))
        if price := text(row, '[data-column="Non-Member"]'):
            segment_prices.append(price)
    prices = dict.fromkeys(segment_prices)
    price = f"{' / '.join(prices)} per segment" if prices else next((
        plain(node.strong.get_text()) for node in doc.select(".programDetail__eligibility > div")
        if node.strong and words(node.get_text(" ", strip=True).split(":", 1)[0]) in {"non member", "nonmember"}
    ), "")
    if segment_dates:
        description += f" Scheduled class dates are {', '.join(segment_dates)}."
    elif last > first:
        description += f" Series runs through {last:%B %-d, %Y}."
    if cutoff := re.search(r"\bOnline ends on ([A-Z][a-z]+ \d{1,2}, \d{4})\b", nonmember.get_text(" ", strip=True)):
        description += f" Online registration for non-members ends {cutoff[1]}."
    eligibility = text(doc, ".programDetail__eligibility")
    ages = re.search(r"\bages (\d+) to (\d+)\b", eligibility)
    age = f"Ages {ages[1]}–{ages[2]}" if ages else ""
    availability = text(doc, ".programDetail__registration-actions")
    status = "sold out" if re.search(r"\bsold out\b|wait\s?list|\b0 out of \d+ spots left", availability, re.I) else "scheduled"
    return record(source, key, url, title, start, end=end, venue=venue, description=description,
                  ticket=url, price=price, status=status, age=age, category=source.category)


def daxko(source, today):
    opener = http.public_opener(HTTPCookieProcessor(CookieJar()))
    detail, cards = daxko_search(source.feed, opener)
    entries = []
    for card in cards:
        times = text(card, ".programResults__date-details .pull-right")
        if not clock_time(times):
            continue
        days = text(card, ".programResults__date-details .pull-left > div").split(" - ", 1)
        first, last = (datetime.strptime(day, "%b %d, %Y").date() for day in (days[0], days[-1]))
        if not today - timedelta(days=1) <= first <= today + timedelta(days=source.horizon_days):
            continue
        href = urlsplit(link(card, "h3 a[href]", detail))
        params = parse_qs(href.query)
        fields = ("program_id", "offering_id", "location_id")
        if (href._replace(query="", fragment="").geturl() != detail or
                not all(len(params.get(field, [])) == 1 and re.fullmatch(r"[A-Za-z0-9]+", params[field][0]) for field in fields)):
            raise ValueError("Daxko returned an invalid offering link")
        url = f"{detail}?{urlencode({field: params[field][0] for field in fields})}"
        doc = BeautifulSoup(http.get(url, opener=opener), "html.parser")
        if listing := daxko_listing(source, doc, params["offering_id"][0], url, first, last):
            entries.append(listing)
    return Snapshot(tuple(entries), today + timedelta(days=source.horizon_days))


def fareharbor_prices(company, ids):
    prices = {}
    endpoint = f"https://fareharbor.com/api/embed/{company}/price-preview/per-availability/v2/"
    for index in range(0, len(ids), 40):
        query = urlencode({"availability_pks": ",".join(ids[index:index + 40])})
        preview = http.get_json(f"{endpoint}?{query}")
        details = preview["details"]
        if (details["currency"], details["currency_decimal_places"]) != ("USD", 2):
            continue
        for row in preview["availabilities"]:
            rate = row.get("price") or {}
            low, high = rate.get("low"), rate.get("high")
            if low is None or low == 0 and not details.get("should_display_zero_as_free"):
                continue
            price = f"From ${low / 100:.2f}"
            if high is not None and high > low:
                price = f"${low / 100:.2f}–${high / 100:.2f}"
            prices[str(row["id"])] = price
    return prices


def fareharbor(source, today):
    feed = urlsplit(source.feed)
    route = re.fullmatch(r"/embeds/book/([a-z0-9-]+)/items/(\d+)/calendar/?", feed.path)
    flow = parse_qs(feed.query).get("flow", [""])[0]
    if (feed.scheme != "https" or feed.netloc != "fareharbor.com" or not route or not flow.isdecimal()
            or not source.include_titles or not source.venue.street):
        raise ValueError("FareHarbor needs a public calendar, a venue and a list of workshop titles")
    company, item_id = route.groups()
    endpoint = f"https://fareharbor.com/api/v1/companies/{company}/items/{item_id}/calendar/"
    titles = set(map(words, source.include_titles))
    through = today + timedelta(days=source.horizon_days)
    month = today.replace(day=1)
    slots = {}
    while month <= through:
        calendar = http.get_json(f"{endpoint}{month:%Y/%m}/?flow={flow}")["calendar"]
        if (calendar["year"], calendar["month"]) != (month.year, month.month):
            raise ValueError("FareHarbor returned a different calendar month")
        dates = [slot for week in calendar["weeks"] for day in week["days"] for slot in day["availabilities"]]
        items = {item["uri"]: item for slot in dates if isinstance(item := slot["item"], dict) and item.get("name")}
        for slot in dates:
            info = slot["item"]
            item = items[info if isinstance(info, str) else info["uri"]]
            if words(item["name"]) not in titles or item.get("is_private") or slot.get("is_unlisted"):
                continue
            if not today <= date.fromisoformat(slot["start_at"][:10]) <= through:
                continue
            sold_out = slot.get("is_sold_out") or slot.get("is_waitlist")
            if not (slot.get("is_bookable") or sold_out):
                continue
            key = str(slot["pk"])
            if not re.fullmatch(r"-?\d+", key):
                raise ValueError("FareHarbor returned an invalid availability ID")
            url = f"https://fareharbor.com/embeds/book/{company}/items/{item['pk']}/availability/{key}/book/"
            slots[key] = (item["name"], url, slot, "sold out" if sold_out else "scheduled")
        month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
    prices = fareharbor_prices(company, list(slots))
    entries = [record(source, key, url, title, slot["start_at"], end=slot["end_at"], ticket=url,
                      description=slot.get("availability_headline"), price=prices.get(key, ""), status=status,
                      category=source.category) for key, (title, url, slot, status) in slots.items()]
    entries.extend(dated_schedule(source, today).listings)
    return Snapshot(tuple(entries), through)


def bookthatapp(source, today):
    through = today + timedelta(days=source.horizon_days)
    query = urlencode({"start": today.isoformat(), "end": (through + timedelta(days=1)).isoformat(),
                       "show_all_course_occurrences": "false", "calendar": "true"})
    payload = http.get_json(f"{source.feed}?{query}")
    venues_by_location = {}
    for key, venue in source.venues.items():
        location_id, _, since = key.partition(" from ")
        effective = date.fromisoformat(since.replace(" ", "-")) if since else date.min
        venues_by_location.setdefault(location_id, {})[effective] = venue
    entries = {}
    for item in payload["schedule"]:
        locations = item["locations"]
        title = plain(item["title"])
        if (item["allDay"] or len(locations) != 1 or online_only(title, "")
                or re.search(r"\bseries\b|\bprivate\b|\bwalk-in reservation\b", title, re.I)):
            continue
        location_id = str(locations[0]["id"])
        start, end = datetime(*item["start"]), datetime(*item["end"])
        day = start.date()
        if not today <= day <= through:
            continue
        venue_dates = venues_by_location.get(location_id, {})
        effective = max((since for since in venue_dates if since <= day), default=None)
        if effective is None:
            continue
        venue = venue_dates[effective]
        handle = item["handle"]
        url = urljoin(source.url, item["url"])
        parts = urlsplit(url)
        if (parts.netloc != urlsplit(source.url).netloc or not web_link(url)
                or parts.path != f"/products/{handle}" or end <= start):
            raise ValueError("BookThatApp returned an invalid workshop link or time")
        title = re.sub(rf"\s+\({re.escape(venue.town)}\)$", "", title)
        key = f"{handle}:{location_id}:{start.isoformat()}"
        status = "sold out" if item["bookedOut"] else "scheduled"
        if key not in entries or entries[key].status == "sold out":
            entries[key] = record(source, key, url, title, start, end=end, venue=venue, ticket=url,
                                  status=status, category=source.category)
    return Snapshot(tuple(entries.values()), through)


def occasion_sessions(source, today):
    page = html(source.feed)
    calendar = page.select_one("turbo-frame#calendar_list_view #time_slots")
    if calendar is None:
        raise ValueError("Occasion registration is missing its session list")
    booking = source.feed.rsplit("/", 1)[0]
    entries = []
    for slot in calendar.select('input[name="order[time_slot_ids][]"][aria-label][value]'):
        weekday, month_day, year, clock, *_ = slot["aria-label"].split(", ", 4)
        day = date_on_page(f"{weekday}, {month_day}, {year}", today)
        start, end = workshop_times(day, clock)
        if not start or not end:
            raise ValueError("Occasion registration has an invalid session time")
        status = "sold out" if "sold out" in slot["aria-label"].casefold() else "scheduled"
        entries.append(record(source, slot["value"], source.url, source.name, start, end=end, ticket=booking,
                              status=status, category=source.category))
    return dated_snapshot(entries, today)


def relentless_dragon(source, today):
    days = html(source.url).select(".page-event-container")
    if not days:
        raise ValueError("Game shop calendar is missing its dated schedule")
    entries = []
    for block in days:
        day = datetime.strptime(text(block, ".dayabbr"), "%b %d %Y").date()
        for heading in block.select(".page-event-description-col h3"):
            title = heading.get_text(" ", strip=True)
            url = link(heading, "a[href]", source.url)
            details = heading.find_next_sibling()
            clock = clock_time(details.get_text(" ", strip=True)) if details else ""
            if url and clock:
                entries.append(schedule_entry(source, url, title, f"{day.isoformat()}T{clock}"))
    if not entries:
        raise ValueError("Game shop calendar has no event times")
    return dated_snapshot(entries, today)


def makeit_labs(source, today):
    cards = html(source.url).select('a.card-link[href]')
    if not cards:
        raise ValueError("Makerspace workshop cards are missing")
    entries = []
    for card in cards:
        url = web_link(card["href"])
        if not url or urlsplit(url).hostname != "www.eventbrite.com":
            continue
        title = text(card, ".card-title")
        summary = text(card, ".card-summary")
        if re.search(r"\b(?:members? only|prior .*required|authorization|shop orientation)\b", f"{title} {summary}", re.I):
            continue
        label, _, time_label = text(card, ".date-value").partition("•")
        clock = clock_time(time_label)
        if not title or not clock:
            raise ValueError("Makerspace workshop is missing a title or time")
        day = date_on_page(label.strip(), today)
        status = "sold out" if re.search(r"sold out|waitlist", text(card, ".badge"), re.I) else "scheduled"
        entries.append(schedule_entry(source, url, title, f"{day.isoformat()}T{clock}", ticket=url,
                                      description=summary, status=status))
    return dated_snapshot(entries, today)


def fooevents(source, today):
    scripts = html(source.url).select("script")
    for script in scripts:
        encoded = re.search(r"var localObj\s*=\s*'((?:\\.|[^'\\])*)';", script.get_text(), re.S)
        if encoded and "fooevents_calendar" in encoded[1]:
            payload = json.loads(json.loads('"' + encoded[1] + '"'))
            break
    else:
        raise ValueError("FooEvents calendar data is missing")
    entries = []
    for event in payload["events"]:
        address = plain(event.get("location"))
        venue_match = re.fullmatch(
            r"(.+?)\s+(\d+\s+.+?),?\s+([A-Za-z .'-]+),\s*(MA|NH)(?:\s+\d{5})?", address)
        if not venue_match:
            raise ValueError(f"FooEvents address is incomplete: {address[:80]}")
        name, street, town, state = venue_match.groups()
        venue = Venue(name.rstrip(" -"), street.rstrip(" ,"), town.strip(), state)
        start = datetime.fromisoformat(event["start"])
        end_clock = clock_time(event.get("unformated_end_time", ""))
        end = datetime.fromisoformat(f"{start.date()}T{end_clock}") if end_clock else None
        if end and end < start:
            end += timedelta(days=1)
        if event.get("allDay"):
            start, end = start.date(), end.date() if end else None
        url = web_link(event.get("url"))
        if not url:
            raise ValueError("FooEvents calendar is missing a booking link")
        status = "sold out" if event.get("in_stock") == "no" else "scheduled"
        title = re.sub(r"\s*\(\d{1,2}/\d{1,2}/\d{2,4}\s+-\s+(?:Derry|Amherst)\)\s*$", "", event["title"])
        entries.append(schedule_entry(source, url, title, start, end=end, venue=venue, ticket=url, status=status))
    return dated_snapshot(entries, today)


def essex_art_center(source, today):
    page = html(source.url)
    events = page.select(".lac-event")
    if not events:
        raise ValueError("Arts center calendar is missing its dated entries")
    entries = []
    for item in events:
        month_heading = item.find_previous("h2", class_="lac-month-title")
        if month_heading is None:
            raise ValueError("Arts center calendar is missing the event year")
        month, year = month_heading.get_text(" ", strip=True).split(" / ", 1)[0].split()
        day_label = text(item, ".lac-date-day")
        if not day_label.isdecimal():
            continue
        day = date_on_page(f"{month} {day_label}, {year}", today)
        fields = [field.strip() for field in text(item, ".lac-meta").split("·")]
        if len(fields) < 3:
            continue
        venue = place(fields[-2], fields[-1], Venue())
        if not venue.town or not venue.street:
            continue
        heading = item.select_one(".lac-event-title")
        title_parts = []
        if heading:
            for child in heading.children:
                if child.name == "br":
                    break
                title_parts.append(child.get_text(" ", strip=True) if child.name else str(child).strip())
        title = " ".join(part for part in title_parts if part)
        if not title:
            continue
        start, end = workshop_times(day, fields[0])
        url = link(item, ".lac-event-title a[href]", source.url) or source.url
        price = "Free" if any(part.startswith("FREE EVENT") for part in fields[1:-2]) else ""
        entries.append(schedule_entry(source, url, title, start or day, end=end, venue=venue, price=price,
                                      description=text(item, ".lac-description")))
    if not entries:
        raise ValueError("Arts center calendar has no dates with local venues")
    return dated_snapshot(entries, today)


def third_space_kitchen(source, today):
    page = html(source.url)
    links = (item["href"] for item in page.select('a.pg-row[href^="/classes/"]'))
    entries = []
    for url, detail in read_details(source.url, links, html):
        title = text(detail, "main h1")
        description = text(detail, ".pd-summary")
        slots = detail.select(".pd-session")
        if not slots:
            raise ValueError("Cooking class detail is missing its advertised sessions")
        for slot in slots:
            venue = source.venues.get(words(text(slot, ".pd-session__where")))
            if venue is None:
                continue
            day = date_on_page(text(slot, ".pd-session__when strong"), today)
            start, end = workshop_times(day, text(slot, ".pd-session__time"))
            if not start or not title:
                raise ValueError("Cooking class session is missing its title or time")
            ticket = link(slot, ".pd-session__cta a[href]", url)
            badge = text(slot, ".pd-session__cta")
            status = "sold out" if re.search(r"sold out|waitlist", badge, re.I) else "scheduled"
            entries.append(schedule_entry(source, url, title, start, end=end, venue=venue,
                                          ticket=ticket, description=description,
                                          price=text(slot, ".pd-session__price"), status=status))
    if not entries:
        raise ValueError("Cooking class index has no sessions at known local venues")
    return dated_snapshot(entries, today)


def rain_classes(source, today):
    catalog = html(source.url)
    links = (item["href"] for item in catalog.select('a[href*="/module/class/"]')
             if not item["href"].endswith("/rent-our-classroom"))
    entries = []
    for url, detail in read_details(source.url, links, html):
        for script in detail.select("script"):
            if match := re.search(r"\bvar event_data\s*=\s*JSON\.stringify\(\s*", script.get_text()):
                enrollments, _ = json.JSONDecoder().raw_decode(script.get_text()[match.end():])
                break
        else:
            raise ValueError("Retail class is missing its enrollment schedule")
        for enrollment in enrollments.values():
            sessions = enrollment["sections"]
            if not sessions:
                continue
            first = sessions[0]
            day = date_on_page(first["date_short"], today)
            if day < today:
                continue
            start, end = workshop_times(day, first["time"])
            if not start:
                raise ValueError("Retail class enrollment is missing its start time")
            description = f"Registration covers {len(sessions)} sessions. See the class page for dates." if len(sessions) > 1 else ""
            sold_out = not enrollment.get("unlimited_seats") and str(enrollment.get("seats")) == "0"
            entries.append(record(source, first["event_id"], url, enrollment["title"], start, end=end,
                                  description=description, minimum=enrollment.get("price"), ticket=url,
                                  status="sold out" if sold_out else "scheduled"))
    return dated_snapshot(entries, today)


def arux_programs(source, today):
    # Category pages rotate three featured courses. The public search lists the full catalog.
    url = urljoin(source.url, "/search")
    links = []
    for _ in range(20):
        body, redirect = http.read_page(url, 15, 8 * 1024 * 1024, ajax=True)
        if redirect:
            raise ValueError("Unexpected Arux search redirect")
        page = BeautifulSoup(body, "html.parser")
        courses = page.select('h2 a[href^="/course/"]')
        if not courses:
            raise ValueError("Arux search returned no courses")
        links.extend(quote(item["href"], safe="/%") for item in courses)
        url = link(page, "a.infinite-more-link", source.url)
        if not url:
            break
        if urlsplit(url).hostname != urlsplit(source.url).hostname or urlsplit(url).path != "/search/results":
            raise ValueError("Unexpected Arux next page")
    else:
        raise ValueError("Too many Arux search pages")
    entries = {}
    for url, detail in read_details(source.url, links, html):
        title = text(detail, "h1")
        for section in detail.select(".course-section[data-section-card]"):
            rows = section.select("table tbody tr")
            if not rows:
                continue
            cells = rows[0].select("td")
            if len(cells) != 3 or not cells[0].has_attr("data-order"):
                raise ValueError("Arux registration is missing its first meeting")
            location = cells[2].get_text(" ", strip=True)
            venue = source.venues.get(words(location))
            if venue is None and words(location) == words(source.venue.name):
                venue = source.venue
            if venue is None:
                continue
            start = datetime.fromisoformat(cells[0]["data-order"])
            if start.date() < today:
                continue
            _, end = workshop_times(start.date(), cells[1].get_text(" ", strip=True))
            description = f"Registration covers {len(rows)} meetings. See the course page for dates." if len(rows) > 1 else ""
            badge = " ".join(item.get_text(" ", strip=True) for item in section.select(".pill-status-icon")).casefold()
            status = "sold out" if re.search(r"\b(?:full|waitlist)\b", badge) else "scheduled"
            listing = schedule_entry(source, url, title, start, end=end, venue=venue, ticket=url,
                                     price=text(section, '[id^="price-badge-"]').removeprefix("Price: "),
                                     description=description, status=status)
            # A course can sell a single session and a series with the same first meeting.
            if prior := entries.get(listing.key):
                if source.id != "prescott-community-center" or prior.end_time != listing.end_time:
                    raise ValueError("Source returned duplicate listing keys")
                status = "sold out" if prior.status == listing.status == "sold out" else "scheduled"
                listing = replace(listing, price_text="", status=status,
                                  description="See registration for enrollment options.")
            entries[listing.key] = listing
    return dated_snapshot(entries.values(), today)


def placefull_calendar(source, today):
    calendar_url = source.feed or source.url
    index = html(calendar_url)
    if not index.select_one(".lc-page .lc-month"):
        raise ValueError("PlaceFull response is missing its calendar")
    entries = {}
    for card in index.select(".lc-month a.lc-card[data-occurrence-id][href]"):
        key = card["data-occurrence-id"]
        title = text(card, ".lc-card-name")
        url = web_link(urljoin(calendar_url, card["href"]))
        if not title or not url:
            raise ValueError("PlaceFull card is missing its name or booking link")
        start = datetime.fromisoformat(key.split(":", 1)[1])
        day, clock = local_parts(start)
        label, dollar, price = text(card, ".lc-card-meta").partition("$")
        displayed, end = workshop_times(date.fromisoformat(day), label.strip())
        if displayed and not displayed.endswith(f"T{clock}"):
            raise ValueError("PlaceFull workshop time disagrees with its booking link")
        status = "sold out" if card.select_one(".lc-sold") else "scheduled"
        entries[key] = record(source, key, url, title, start, end=end, price=dollar + price, ticket=url, status=status)
    return dated_snapshot(entries.values(), today)


def recdesk_programs(source, today):
    catalog = html(source.url)
    links = (item["href"] for item in catalog.select('a[href*="/Community/Program/Detail?programId="]'))
    entries = []
    for url, detail in read_details(source.feed, links, html):
        title = text(detail, "h2") or text(detail, "h1")
        rows = []
        fees = []
        for table in detail.select("table.table-reflow"):
            fields = [th.get_text(" ", strip=True) for th in table.select("thead th")]
            if fields == ["Date", "Day", "Start Time", "End Time", "Location"]:
                for row in table.select("tbody tr"):
                    cells = row.find_all(("th", "td"), recursive=False)
                    if len(cells) == len(fields):
                        rows.append([cell.get_text(" ", strip=True) for cell in cells])
            if text(table, "caption") == "Program Fees":
                fees = [cell.get_text(" ", strip=True) for cell in table.select("tbody td:last-child")]
        if not rows:
            continue
        if not title:
            raise ValueError("RecDesk program is missing its title")
        # Participants enroll once for a class with several meetings.
        day, _, start_label, end_label, facility = rows[0]
        venue = source.venues.get(words(facility))
        if not venue:
            continue
        day = datetime.strptime(day, "%m/%d/%Y").date()
        start, end = workshop_times(day, f"{start_label} - {end_label}")
        if not start:
            raise ValueError("RecDesk program is missing its start time")
        title = re.sub(r"^\d+\s+-\s+|\s+\d{1,2}/\d{1,2}$", "", title)
        description = f"Registration covers {len(rows)} sessions. See the program page for the full schedule." if len(rows) > 1 else ""
        entries.append(schedule_entry(source, url, title, start, end=end, venue=venue,
                                      ticket=url, price=fees[0] if len(fees) == 1 else "", description=description))
    if not entries:
        raise ValueError("RecDesk catalog is missing dated programs at known local venues")
    return dated_snapshot(entries, today)
