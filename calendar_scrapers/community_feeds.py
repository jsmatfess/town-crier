"""Local calendars with publisher-specific date, room and admission conventions."""

import re
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit

from .feed_common import Snapshot, at, clock_time, dated_snapshot, html, link, record, text
from .model import plain, street_key, words
from .workshop_feeds import schedule_entry


def _rows(page, selector):
    rows = page.select(selector)
    if not rows:
        raise ValueError(f"Missing calendar rows: {selector}")
    return rows


def _upcoming(source, today, day):
    return today <= day < today + timedelta(days=source.horizon_days)


def _weekday_date(label, today):
    # Only infer a missing year in the current window. Never push an expired
    # listing forward to the next year in which its weekday happens to match.
    weekday, month, number, *year = label.replace(",", "").split()
    for y in ([int(year[0])] if year else [today.year, today.year + 1]):
        try:
            day = datetime.strptime(f"{month[:3]} {number} {y}", "%b %d %Y").date()
        except ValueError:
            continue
        if day >= today and day.strftime("%a").lower() == weekday[:3].lower():
            return day
    return None


def _slot(source, day, title, label, *, url=None, venue=None, **fields):
    # A shared suffix in "5–8pm" applies to both clocks. Midnight finishes
    # like "7 PM–2 AM" have an explicit suffix on each side.
    first, *rest = re.split(r"\s*[-–]\s*|\s+to\s+", label, flags=re.I)
    if rest and not clock_time(first) and re.fullmatch(r"\d{1,2}(:\d\d)?", first):
        first += rest[0][-2:]
    start_clock = clock_time(first)
    if not title or not start_clock or len(rest) > 1:
        raise ValueError(f"Invalid event or time: {title} {label}")
    start = f"{day}T{start_clock}"
    end = None
    if rest:
        finish = clock_time(rest[0])
        if not finish or finish == start_clock:
            raise ValueError(f"Invalid end: {label}")
        end = f"{day + timedelta(days=finish < start_clock)}T{finish}"
    key = f"{url or source.url}#{start}:{words(title)}:{words(venue.name) if venue else ''}"
    return record(source, key, url or source.url, title, start, end=end, venue=venue, **fields)


def dewey_hall(source, today):
    entries = []
    # The desktop collection repeats shows and also contains featured cards.
    for row in _rows(html(source.url), ".overlay-cms:has(a.event-title-mobile)"):
        title = text(row, ".event-title-mobile")
        if re.search(r"\b(private|closed|members[- ]only|online only|cancell?ed)\b", title, re.I):
            continue
        parts = [node.get_text(strip=True) for node in row.select(".date-time-box-mobile > *")]
        weekday, month_day, clock = parts
        day = _weekday_date(f"{weekday} {month_day}", today)
        if day and _upcoming(source, today, day):
            entries.append(_slot(source, day, title, clock, url=link(row, ".event-title-mobile", source.url)))
    return dated_snapshot(entries, today)


def nesfa(source, today):
    entries = []
    for row in _rows(html(source.url), ".events-list .the-event"):
        # The same calendar includes remote meetings and offsite conventions.
        if not row.select_one('a[href$="/events/the-clubhouse/"]'):
            continue
        title = text(row, ".the-date")
        if title not in source.include_titles:
            continue
        label, times = plain(text(row, "strong")).split("•")
        day = datetime.strptime(label.strip(), "%A, %B %d, %Y").date()
        if _upcoming(source, today, day):
            times = times.strip().replace("12:00 Noon", "12:00pm").removesuffix(" to whenever")
            entries.append(_slot(source, day, title, times, description=plain(str(row))))
    return dated_snapshot(entries, today)


def burren(source, today):
    entries = []
    day = None
    for node in _rows(html(source.url), "td.HEADER, td.Room"):
        if "HEADER" in node["class"]:
            day = _weekday_date(node.get_text(strip=True), today)
            continue
        if not day or not _upcoming(source, today, day):
            continue
        table = node.find_parent("table").find_parent("table")
        venue = source.venues[words(node.get_text(strip=True))]
        title = text(table, "span.BAND")
        description = text(table, "span.Text")
        if title == "TBD" or re.search(r"\b(private|closed session|cancell?ed)\b", title + " " + description, re.I):
            continue
        # A double bill has two separate performances. A jam has a time range.
        for label in text(table, "span.Time").rstrip(":").split("&"):
            entries.append(_slot(source, day, title, label.strip(), venue=venue, description=description))
    return dated_snapshot(entries, today)


def capitol_center(source, today):
    entries = []
    for card in _rows(html(source.url), "article.event-card"):
        label = text(card, ".event-card__overlay-date")
        if " - " in label:
            continue  # A production run doesn't establish each performance.
        day = datetime.strptime(label, "%b %d, %Y | %I:%M %p").date()
        if not _upcoming(source, today, day):
            continue
        venue = source.venues[words(text(card, ".event-card__overlay-venue"))]
        url = link(card, ".event-card__overlay-button--secondary", source.url)
        entries.append(_slot(source, day, text(card, ".event-card__overlay-title"), label.split("|")[1],
                             venue=venue, url=url, ticket=link(card, ".event-card__overlay-button--primary", source.url)))
    return dated_snapshot(entries, today)


def great_american_beer_hall(source, today):
    entries = []
    for card in _rows(html(source.url), "td a[data-event-type]"):
        if card["data-event-type"] not in {"community", "entertainment", "special"}:
            continue
        day = date.fromisoformat(card.find_parent("td").select_one("time[datetime]")["datetime"])
        label = text(card, ".event-calendar-slot span")
        if not _upcoming(source, today, day) or label == "Time to be announced":
            continue
        doors, _, show = label.partition(" · Show ")
        entries.append(_slot(source, day, text(card, ".event-calendar-slot strong"), show or label,
                             url=urljoin(source.url, card["href"]), doors=clock_time(doors) if show else "",
                             price="Free" if text(card, ".event-calendar-admission") == "Free Entry" else ""))
    return dated_snapshot(entries, today)


def discovery_museum(source, today):
    entries = []
    for index in range(6):
        page = html(source.url + (f"?page={index}" if index else ""))
        for row in _rows(page, ".view-calendar article.node--type-event"):
            start, end = (datetime.fromisoformat(t["datetime"]) for t in row.select(".event-hours time[datetime]"))
            if start.date() >= today + timedelta(days=source.horizon_days):
                return dated_snapshot(entries, today)
            title = text(row, ".event-title a")
            if start.date() < today or re.search(r"members[- ]only|private event", title, re.I):
                continue
            url = link(row, ".event-title a", source.url)
            entries.append(record(source, f"{url}#{start.isoformat()}", url, title, start.isoformat(),
                                  end=end.isoformat()))
        if not page.select_one(".pager__item--next a"):
            return dated_snapshot(entries, today)
    raise ValueError("Discovery Museum calendar exceeds page limit")


def events_manager(source, today):
    """WordPress Events Manager publishes both modal and list views."""
    page = html(source.url)
    entries = {}
    for row in _rows(page, ".em-event.em-item:has(.em-event-time)"):
        modal = row.find_parent(class_="em-cal-event-content")
        anchor = (modal or row).select_one(".em-modal-title a[href], .em-item-title a[href]")
        if not anchor:
            continue
        label = text(row, ".em-event-date")
        if re.search(r"[-–—]", label):
            continue  # An exhibition range is not a schedule of daily openings.
        if "/" in label:
            day = datetime.strptime(label, "%m/%d/%Y").date()
        else:
            label = re.sub(r"^\w+, ", "", label)
            month, rest = label.split(" ", 1)
            day = datetime.strptime(f"{month[:3]} {rest}", "%b %d, %Y").date()
        venue = source.venues.get(words(text(row, ".em-event-location")))
        if not venue or not _upcoming(source, today, day):
            continue
        title = anchor.get_text(" ", strip=True)
        if re.search(r"\b(private|members[- ]only|cancell?ed)\b", title, re.I):
            continue
        url = urljoin(source.url, anchor["href"])
        times = text(row, ".em-event-time").replace("—", "–")
        entry = _slot(source, day, title, times, venue=venue, url=url, description=text(row, ".em-item-desc"))
        entries[entry.key] = entry
    return dated_snapshot(entries.values(), today)


def rocketfusion(source, today):
    """Use the dated list under the grid, with its occurrence-specific URLs."""
    entries = {}
    page = html(source.url)
    end = today + timedelta(days=source.horizon_days - 1)
    pages = [(source.url, page)]
    if end.month != today.month:
        following = link(page, "a.right-arrow[href]", source.url)
        next_url = urlsplit(following)
        if next_url.netloc == urlsplit(source.url).netloc and next_url.path.startswith("/d/0/"):
            pages.append((following, html(following)))
    for page_url, calendar in pages:
        if not calendar.select_one(".calendarItemP, .calendarDateInner"):
            raise ValueError("Missing RocketFusion calendar")
        for row in calendar.select(".calendarItemP"):
            title = text(row, "strong.title")
            if not title or re.search(r"\b(closed|cancelled|canceled|private)\b", title, re.I):
                continue
            location = words(text(row, ".synopsis"))
            if location not in source.venues:
                continue
            start = row.select_one('meta[itemprop="startDate"]')["content"]
            if "T" not in start or not _upcoming(source, today, datetime.fromisoformat(start).date()):
                continue
            url = link(row, "a.title[href]", page_url) or page_url
            finish = row.select_one('meta[itemprop="endDate"]')
            status = row.select_one('meta[itemprop="eventStatus"]')
            if status and not status["content"].endswith("EventScheduled"):
                continue
            key = f"{start}:{location}:{words(title)}"
            entries[key] = record(source, key, url, title, start, venue=source.venues[location],
                                  end=finish["content"] if finish else None)
    return dated_snapshot(entries.values(), today)


def booklovers_gourmet(source, today):
    # The embedded iCalendar links are all-day even for timed book groups.
    entries = []
    for row in _rows(html(source.url), "article:has(h3)"):
        spans = row.select("h3 + p > span")
        if len(spans) != 2:
            continue
        label, times = (s.get_text(strip=True) for s in spans)
        if not re.fullmatch(r"[A-Za-z]+ \d{1,2}, \d{4}", label):
            continue
        day = datetime.strptime(label, "%B %d, %Y").date()
        if _upcoming(source, today, day):
            entries.append(_slot(source, day, text(row, "h3"), times, description=text(row, "h3 + p + p")))
    return dated_snapshot(entries, today)


def nh_first_day_hikes(source, today):
    last = today + timedelta(days=source.horizon_days - 1)
    day = date(last.year, 1, 1)
    if day < today:
        return Snapshot((), last)
    url = re.sub(r"-\d{4}$", f"-{day.year}", source.url)
    page = html(url)
    main = page.select_one("main")
    if not main or f"January 1, {day.year}" not in plain(str(main)):
        raise ValueError("Unconfirmed New Hampshire First Day Hikes year")
    if "Registration is required" not in plain(str(main)):
        raise ValueError("Check New Hampshire hike registration requirements")
    # Each park starts with a registration link. Split there even when a
    # northern park has no configured venue, so its time cannot leak across.
    links = _rows(main, 'a[href^="https://newhampshirestateparks.reserveamerica.com/"]')
    for anchor in links:
        anchor.insert_before(" |PARK| ")
    sections = plain(str(main)).split("|PARK|")[1:]
    entries = []
    for anchor, section in zip(links, sections, strict=True):
        name = anchor.get_text(" ", strip=True).removesuffix(" - HQ")
        venue = source.venues.get(words(name))
        if not venue or re.search(r"cancell?ed|sold out|registration is full", section, re.I):
            continue
        address = re.search(r"Address:\s*(.+?)\s+NH\s+\d{5}", section)
        if not address or street_key(address[1]) != street_key(f"{venue.street} {venue.town}"):
            raise ValueError(f"Recheck {name} trailhead")
        times = re.search(r"Event begins at (\d+:\d\d[ap]m) and ends at (\d+:\d\d[ap]m)", section, re.I)
        if not times:
            raise ValueError(f"Missing {name} hike time")
        entries.append(schedule_entry(source, url, f"First Day Hike at {venue.name}", at(day, times[1]),
                                      end=at(day, times[2]), venue=venue, ticket=anchor["href"],
                                      description="Advance registration required. " + section[:section.index(times[0])]))
    return Snapshot(tuple(entries), last)
