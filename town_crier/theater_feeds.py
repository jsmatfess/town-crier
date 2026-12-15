"""Collect individual performances from public theater schedules and box offices."""

import calendar
import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from .feed_common import (Snapshot, at, date_on_page, html, link, read_details, record, status_title, text,
                          visible_price, workshop_times)
from .http import get
from .model import plain, web_link, words
from .workshop_feeds import dated_schedule, schedule_entry


def embedded_json(url, marker):
    page = get(url).decode("utf-8")
    return json_after(page, marker)


def json_after(page, marker):
    match = re.search(marker, page)
    if not match:
        raise ValueError("Public performance data is missing")
    data, _ = json.JSONDecoder().raw_decode(page[match.end():].lstrip())
    return data


def curtain(day, label):
    start = at(day, label)
    if "T" not in start:
        raise ValueError("Performance has no curtain time")
    return start


def batavia_fine_arts(source, today):
    first = today.replace(day=1)
    through = today + timedelta(days=source.horizon_days)
    month = first
    entries = {}
    while month <= through:
        month_key = f"{calendar.month_abbr[month.month]}-{month.year}"
        doc = html(f"{source.url}?month={month_key}")
        selected = doc.select_one(".navigation__month-nav option[selected]")
        if selected is None or parse_qs(urlsplit(selected["value"]).query).get("month") != [month_key]:
            raise ValueError("Fine Arts Centre calendar returned a different month")
        for show in doc.select(".xdgp-calendar-main li.event"):
            classes = set(show.get("class", ()))
            url = link(show, ':scope > a[href]', source.url)
            if not url or urlsplit(url).netloc != urlsplit(source.url).netloc:
                continue
            public_program = classes & {"xdgp_genre-theatre", "mc_series-national-tours"}
            category = next((category for label, category in (("theatre", "Theater"), ("comedy", "Comedy"),
                             ("music", "Music")) if f"xdgp_genre-{label}" in classes), source.category)
            for slot in show.select("li.performance"):
                ticket = link(slot, "a.action__buy[href]", source.url)
                status, _ = status_title(text(slot, ".performance__status"))
                # The calendar also includes district ceremonies, school concerts and streams.
                if not (ticket or public_program) or ("xdgp_genre-on-air" in classes and not ticket):
                    continue
                calendar_option = slot.select_one("option.gcal[value]")
                if calendar_option is None:
                    raise ValueError("Fine Arts Centre performance has no calendar date")
                fields = parse_qs(urlsplit(calendar_option["value"]).query)
                start = datetime.fromisoformat(fields["dates"][0].split("/")[0])
                venue = source.venues.get(words(fields.get("location", [""])[0].split(",")[0]))
                if not venue or not first <= start.date() <= through:
                    continue
                title = fields["text"][0]
                description = fields.get("details", [""])[0].partition("Event information:")[0]
                key = f"{url}#{start.isoformat()}"
                entries[key] = record(source, key, url, title, start, venue=venue, ticket=ticket, status=status,
                                      description=description, price=visible_price(description), category=category)
        month = (month + timedelta(days=32)).replace(day=1)
    return Snapshot(tuple(entries.values()), through)


def paramount_calendar(source, _today):
    def calendar_page(name, value):
        query = urlencode({f"{name}[]": value})
        return html(f"{source.url}?{query}")

    # Event-type filters label the production cards. Venue filters populate the performance calendar.
    categories = {}
    for type_id, category in ((49, "Comedy"), (54, "Arts & culture"), (52, "Music"), (53, "Theater")):
        doc = calendar_page("filter_event_type", type_id)
        for anchor in doc.select('.showing-card--content a[href*="/show/"]'):
            categories[urljoin(source.url, anchor["href"])] = category

    entries = {}
    for venue_id, venue in source.venues.items():
        doc = calendar_page("venue", venue_id)
        script = doc.select_one('script[data-hook="eventCalendar.configuration"]')
        if script is None:
            raise ValueError("Paramount calendar is missing its performances")
        for row in json.loads(script.get_text())["events"]:
            day = date.fromisoformat(row["date"])
            start, end = workshop_times(day, row["time"])
            url = web_link(row["url"])
            if not start or not url or urlsplit(url).netloc != urlsplit(source.url).netloc:
                raise ValueError("Paramount performance has an invalid time or program link")
            ticket = row.get("ticket_url", "")
            key = f"{venue_id}:{url}#{start}"
            entries[key] = record(source, key, url, row["title"], start, end=end, venue=venue,
                                  ticket=ticket if ticket != url else "", description=row.get("excerpt"),
                                  category=categories.get(url))
    return Snapshot(tuple(entries.values()))


def arts_people(source, today):
    catalog = html(source.feed)
    if not catalog.select_one('table:has(.show_text_div), form[action*="ticketing"], #body_main'):
        raise ValueError("Arts People box office is missing its show catalog")
    entries = []
    shows = {urljoin(source.feed, a["href"]): text(a.find_parent("tr"), '.show_text_div [id="description"] > p > strong')
             for a in catalog.select('tr a[href^="/?show="]')}
    pages = read_details(source.feed, shows, html) if shows else ()
    for url, doc in pages:
        title = shows[url]
        name = doc.select_one('meta[property="og:title"]')
        if not title and name:
            title = plain(name.get("content"))
        if not title:
            raise ValueError("Arts People performance page has no production title")
        info = text(doc, 'span[id="11400"]')
        venue = next((venue for label, venue in source.venues.items() if f" {label} " in f" {words(info)} "), None)
        if source.venues and venue is None:
            continue
        description = doc.select_one('meta[property="og:description"]')
        description = plain(description.get("content")) if description else ""
        for slot in doc.select('#TBLperformances table[id="TBL4600"]'):
            label = text(slot, "td")
            shown = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", label, flags=re.I)
            day = date_on_page(shown, today)
            state, _ = status_title(text(slot, 'span[id="sold_out_text"]'))
            entries.append(schedule_entry(source, url, title, curtain(day, shown), venue=venue, ticket=url,
                                          description=description, status=state))
    return Snapshot(tuple(entries))


def on_the_stage(source, today):
    catalog = html(source.feed)
    if not any(words(node.get_text()) == "buy tickets" for node in catalog.select("h1")):
        raise ValueError("On The Stage box office is missing its ticket catalog")
    entries = []
    links = [a["href"] for a in catalog.select('a[href^="/show/"][href$="/tickets"]')]
    pages = read_details(source.feed, links, lambda url: embedded_json(url, r"\beventList\s*:\s*(?=\[)")) if links else ()
    for url, rows in pages:
        for row in rows:
            shown = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", row["date"].strip(), flags=re.I)
            start = datetime.strptime(shown, "%a. %B %d %Y, %I:%M %p")
            entries.append(record(source, row["artix_event_id"], url, row["title"], start, ticket=url))
    slots = {(words(item.title), item.start_date, item.start_time) for item in entries}
    entries.extend(item for item in dated_schedule(source, today).listings
                   if (words(item.title), item.start_date, item.start_time) not in slots)
    return Snapshot(tuple(entries))


def eventon_theater(source, today):
    index = html(source.url)
    links = (a["href"] for a in index.select('a[href*="/calendar/buy-tickets-to-"]'))
    entries = []
    for url, doc in read_details(source.url, links, html):
        for slot in doc.select(".eventon_list_event[data-event_id]"):
            display = slot.select_one(".evoet_dayblock[data-smon][data-syr]")
            if display is None:
                raise ValueError("EventON performance has no calendar day")
            day_number = text(display, ".evo_start .date")
            day = datetime.strptime(f'{display["data-smon"]} {day_number} {display["data-syr"]}', "%B %d %Y").date()
            title = text(slot, ".evcal_event_title")
            ticket = link(slot, 'a.evcal_list_a[href*="/performance/"]', url)
            state = "cancelled" if "cancelled" in slot.get("class", []) else "scheduled"
            if not ticket and state == "scheduled":
                continue
            entries.append(record(source, slot["data-event_id"], url, title,
                                  curtain(day, text(display, ".evo_start .time")), ticket=ticket, status=state))
    if not entries:
        raise ValueError("EventON ticket pages have no performances")
    return Snapshot(tuple(entries))


def lyric_stage(source, today):
    index = html(source.url)
    links = (a["href"] for a in index.select('main a[href*="/buy-tickets?id="]'))
    entries = []
    for url, doc in read_details(source.url, links, html):
        title = text(doc, "main h1")
        production = link(doc, 'main a[href*="/production/"]', url) or url
        for block in doc.select("main main > div:has(> h3)"):
            day = datetime.strptime(text(block, "h3"), "%A, %B %d, %Y").date()
            for a in block.select('a[href*="/instances/"]'):
                ticket = web_link(a["href"])
                start = curtain(day, text(a.parent, "p"))
                entries.append(record(source, ticket, production, title, start, ticket=ticket))
    if not entries:
        raise ValueError("Lyric Stage ticket pages have no performances")
    return Snapshot(tuple(entries))


def american_repertory(source, today):
    data = embedded_json(source.feed, r'\bvar attendable\s*=\s*(?=\{\s*"calendarInstances")')
    through = today + timedelta(days=source.horizon_days)
    shows = {}
    for row in data["calendarInstances"]:
        day = date.fromisoformat(row["post_date"][:10])
        if not today - timedelta(days=14) <= day <= through:
            continue
        show = row["parent"]
        slug = show["post_name"]
        # Two internal test dates have no public production page.
        if slug == "substrakt-test" and plain(show["post_title"]) == "Substrakt Test":
            continue
        if not re.fullmatch(r"[a-z0-9-]+", slug):
            raise ValueError("A.R.T. calendar returned an invalid production link")
        url = urljoin(source.url, f"/shows-events/{slug}/")
        shows.setdefault(url, []).append(row)
    entries = []
    pages = read_details(source.url, shows, html) if shows else ()
    for url, doc in pages:
        venue_name = text(doc, ".c-masthead__venue")
        if words(venue_name) not in source.venues:
            raise ValueError(f"A.R.T. calendar returned an unconfigured venue {venue_name!r}")
        venue = source.venues[words(venue_name)]
        for row in shows[url]:
            status, _ = status_title(plain(row["availibility"]))
            entries.append(record(source, row["ID"], url, row["parent"]["post_title"], row["post_date"],
                                  venue=venue, ticket=row["bookingURL"], status=status))
    return Snapshot(tuple(entries), through)


def umbrella_stage(source, today):
    index = html(source.url)
    links = (a["href"] for a in index.select('.field-name-body a[href*="/production/"]'))
    entries = []
    for url, doc in read_details(source.url, links, html):
        slots = doc.select(".field-name-field-dates2 .date-display-single[content]")
        if not slots:
            raise ValueError("Umbrella production page has no curtain times")
        title = text(doc, "h1")
        ticket = link(doc, '.field-name-body a[href*="secure.theumbrellaarts.org/overview/"]', url)
        for slot in slots:
            entries.append(schedule_entry(source, url, title, slot["content"], ticket=ticket))
    return Snapshot(tuple(entries))


def audienceview_results(url):
    # AudienceView embeds JS string literals with escaped apostrophes in its search results.
    page = get(url).decode("utf-8").replace("\\'", "'")
    columns = json_after(page, r"\bsearchNames\s*:")
    rows = json_after(page, r"\bsearchResults\s*:")
    return [dict(zip(columns, row, strict=True)) for row in rows]


def north_shore_music_theatre(source, today):
    catalog = audienceview_results(source.feed)
    pending = [item for item in catalog if item["name"] in {"MUSICALS", "SHAKESPEARE"}]
    if not pending:
        raise ValueError("North Shore Music Theatre box office is missing its stage catalog")
    entries = []
    visited = set()
    while pending:
        article = pending.pop(0)
        key = article["id"]
        if key in visited:
            continue
        if len(visited) >= 40 or not re.fullmatch(r"[A-Fa-f0-9-]{36}", key):
            raise ValueError("Invalid or excessive AudienceView article links")
        visited.add(key)
        query = urlencode({"doWork::WScontent::loadArticle": "Load",
                           "BOparam::WScontent::loadArticle::article_id": key})
        url = f"{source.feed}?{query}"
        for row in audienceview_results(url):
            if row["object_type"] == "A":
                pending.append(row)
            elif row["object_type"] == "P":
                title = row["data1"] or row["series_name"]
                if words(title) == "a christmas carol":
                    title = "A Christmas Carol: A Musical Ghost Story"
                start = datetime.strptime(row["start_date"], "%m-%d-%Y %I:%M %p")
                price = row["min_price"].replace("$", "").replace(",", "")
                status = "sold out" if row["sales_status"] == "S" and row["availability_num"] == "0" else "scheduled"
                entries.append(record(source, row["id"], url, title, start, ticket=url,
                                      minimum=price or None, status=status))
    return Snapshot(tuple(entries))
