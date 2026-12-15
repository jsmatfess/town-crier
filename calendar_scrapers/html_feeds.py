"""Calendars with dated HTML cards or explicit program schedules."""

import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from .feed_common import dated_snapshot, html, link, read_details, status_title, text, workshop_times
from .model import street_key, words
from .workshop_feeds import schedule_entry


def selected(source, title):
    return not source.include_titles or words(status_title(title)[1]) in set(map(words, source.include_titles))


def session(source, url, title, day, hours, **fields):
    start, end = workshop_times(day, hours)
    if not start or not title or not url or (re.search(r"[-–—]|\bto\b", hours) and not end):
        raise ValueError("Incomplete calendar entry")
    return schedule_entry(source, url, title, start, end=end, **fields)


def calendar(entries, today):
    # Some sites publish the same start in both list and month views.
    distinct = {}
    for row in entries:
        if distinct.setdefault(row.key, row) != row:
            raise ValueError("Conflicting calendar entries")
    if not distinct:
        raise ValueError("No matching calendar entries. Check publisher format and coverage.")
    return dated_snapshot(distinct.values(), today)


def town_notices(source, today):
    entries = []
    for card in html(source.url).select(".type-event"):
        venue = source.venues.get(words(text(card, ".location")))
        title = text(card, ".entry-title a")
        if not venue or not selected(source, title):
            continue
        day = datetime.strptime(text(card, ".date-box"), "%b %d %Y").date()
        entries.append(session(source, link(card, ".entry-title a[href]", source.url), title,
                               day, text(card, ".start-time"), venue=venue))
    return calendar(entries, today)


def town_grid(source, today):
    doc = html(source.url)
    month = text(doc, "title").partition(" Calendar")[0]
    entries = []
    for card in doc.select("table#calendar td .calendarItem[data-title]"):
        note = BeautifulSoup(card["data-title"], "html.parser")
        venue = source.venues.get(words(text(note, ".cal-description")))
        title = text(note, ".cal-title a")
        if not venue or not title or not selected(source, title):
            continue
        number = text(card.find_parent("td"), ".calendarDateNumber")
        day = datetime.strptime(f"{month} {number}", "%B %Y %d").date()
        hours = re.sub(r"\b([ap])\b", r"\1m", text(note, ".cal-time"))
        if not hours and re.search(r"closed|out of office", title, re.I):
            continue
        status = "cancelled" if re.search(r"\bcancell?ed\b", text(note, ".cal-title"), re.I) else "scheduled"
        entries.append(session(source, link(note, ".cal-title a[href]", source.url), title,
                               day, hours, venue=venue, status=status))
    return calendar(entries, today)


def library_day(label, today):
    # Upcoming lists omit the year. Only accept a nearby date with the printed weekday.
    match = re.fullmatch(r"(\w+),\s+([A-Za-z]+)\.? (\d{1,2})", label)
    if match:
        for year in (today.year, today.year + 1):
            try:
                day = datetime.strptime(f"{match[2][:3]} {match[3]} {year}", "%b %d %Y").date()
            except ValueError:
                continue
            if -7 <= (day - today).days <= 180 and day.strftime("%A") == match[1]:
                return day
    raise ValueError(f"Unconfirmed library date {label!r}")


def engaged_patrons(source, today):
    entries = []
    for card in html(source.url).select(".LEEventWrapper"):
        title = text(card, ".LETitle")
        if not selected(source, title):
            continue
        label, _, hours = text(card, ".LEDate").rpartition(", ")
        url = link(card, ".LETitle a[href]", source.url)
        entries.append(session(source, url, title, library_day(label, today), hours,
                               description=text(card, ".LEDescription"),
                               ticket=url if card.select_one(".LERegistration form") else ""))
    return calendar(entries, today)


def assabet_list(source, today):
    entries = []
    base = source.feed or source.url
    for card in html(base).select(".listing-event.event"):
        title = text(card, "h3 a")
        if not selected(source, title):
            continue
        address = text(card, ".event-location-address").split(",")
        if len(address) < 2 or words(address[1]) != words(source.venue.town):
            continue
        if street_key(address[0]) != street_key(source.venue.street).replace(" north ", " n "):
            continue
        branch = text(card, ".event-location-branch")
        room = text(card, ".event-location-location")
        venue = replace(source.venue, name=" · ".join(filter(None, (branch, room))))
        entries.append(session(source, link(card, "h3 a[href]", base), title,
                               library_day(text(card, ".event-day"), today),
                               text(card, ".event-time"), venue=venue))
    return calendar(entries, today)


def mec_library(source, today):
    entries = []
    for cell in html(source.url).select("[data-mec-cell]"):
        for card in cell.select(".mec-event-article, a.mec-monthly-tooltip[href]"):
            title = text(card, ".mec-event-title")
            if source.id == "ma-iccwne-westcomm":
                title = {"Sunday Trad Seisiún": "Sunday Traditional Irish Music Session",
                         "The Healys: Live Irish Music": "The Healys Live Irish Music"}.get(title, title)
            if not selected(source, title):
                continue
            day = date.fromisoformat(cell["data-mec-cell"])
            if card.name == "a":
                detail = cell.find(id=card["data-tooltip-content"].removeprefix("#"))
                if not detail:
                    raise ValueError("Missing event tooltip")
                hours = text(detail, ".mec-tooltip-event-time")
                url = urljoin(source.url, card["href"])
                description = text(detail, ".mec-tooltip-event-content")
            else:
                hours = text(card, ".mec-event-time")
                url = link(card, ".mec-event-title a[href]", source.url)
                description = ""
            entries.append(session(source, url, title, day, hours, description=description))
    return calendar(entries, today)


def simple_calendar(source, today):
    entries = []
    # Use the full month cards, not the abbreviated upcoming-events sidebar.
    for card in html(source.url).select("li.simcal-event"):
        title = text(card, ".simcal-event-title").removesuffix(" *Register*")
        if not selected(source, title):
            continue
        start = card.select_one("[itemprop=startDate]")["content"]
        end = card.select_one("[itemprop=endDate]")["content"]
        description = text(card, ".simcal-event-description")
        location = text(card, "[itemprop=location]").partition(",")[0]
        if title == "Balance Class":
            if datetime.fromisoformat(start).weekday() != 1 or words(location) != "hancock town hall":
                continue
        elif not location and description and "…" not in description:
            if title == "Beaded Snowflake Workshop" and "community room" in description.lower():
                location = "Buckland Public Library Community Room"
            elif title == "Coil Basket Making Workshop" and "register" in description.lower():
                location = "Buckland Public Library"
        venue = source.venues.get(words(location))
        if venue:
            entries.append(schedule_entry(source, source.url, title, start, end=end,
                                          venue=venue, description=description))
    return calendar(entries, today)


def acton_art(source, today):
    doc = html(source.url)
    terms = re.search(r"Ages: (\d+ to \d+) Time: (.+?) Tuition: (\$\d+) per day",
                      " ".join(doc.get_text(" ", strip=True).split()))
    heading = doc.find(string=re.compile(r"\d{4}-\d{4} Half Day Wednesday Workshop Dates:"))
    if not terms or not heading:
        raise ValueError("Missing workshop terms or school year")
    fall, spring = map(int, heading.strip().split()[0].split("-"))
    if spring != fall + 1:
        raise ValueError("Invalid school year")
    ticket = next((urljoin(source.url, a["href"]) for a in doc.select("a[href]")
                   if a.get_text(strip=True) == "CLICK TO REGISTER"), "")
    entries = []
    for column in heading.find_next("div", class_="s3_row").select("p"):
        for label in column.stripped_strings:
            month, number = label.split()
            month = datetime.strptime(month, "%B").month
            day = date(fall if month >= 8 else spring, month, int(number))
            if day < today:
                continue
            if day.weekday() != 2:
                raise ValueError("Workshop date is not Wednesday")
            entries.append(session(source, source.url, "Half Day Wednesday Art Workshop", day,
                                   terms[2], price=terms[3], description=f"Ages {terms[1]}.", ticket=ticket))
    return calendar(entries, today)


def guthrie_programs(source, today):
    doc = html(source.url)
    page = " ".join(doc.get_text(" ", strip=True).split())
    if (not re.search(r"Praise Sunday: [^.]+held on the first Sunday of each month from 11:00 AM to noon\. "
                      r"All are welcome to attend\. Free Community Lunch: Held every Wednesday from 12PM to 1PM\. "
                      r"Musical Instrument Lending Library:", page)
            or re.search(r"\b(cancel\w*|closed|except\w*|postpon\w*|suspended)\b", page, re.I)):
        raise ValueError("Review Guthrie program rules and exceptions")
    entries = []
    for offset in range(28):
        day = today + timedelta(days=offset)
        if day.weekday() == 2:
            entries.append(session(source, source.url, "Community Lunch", day, "12pm-1pm", price="Free"))
        elif day.weekday() == 6 and day.day <= 7:
            entries.append(session(source, source.url, "Praise Sunday", day, "11am-12pm",
                                   description="Interfaith service. All are welcome."))
    return calendar(entries, today)


def carle_after_dark(source, today):
    index = html(source.url)
    links = [a["href"] for a in index.select("article.node--type-event .event-listing__title a[href]")
             if "/visit/programs-events/carle-after-dark-" in a["href"]]
    entries = []
    for url, doc in read_details(source.url, links, html):
        title = text(doc, "h1.page-title")
        main = doc.select_one("main")
        if not title.startswith("The Carle After Dark") or not main or "Pay as you wish!" not in " ".join(main.text.split()):
            raise ValueError("Review Carle program and admission")
        field = main.select_one(".field--name-field-date")
        start, end = [node["datetime"] for node in field.select("time[datetime]")]
        entries.append(schedule_entry(source, url, title, start, end=end, price="Pay what you wish"))
    return calendar(entries, today)




def town_cards(source, today):
    entries = []
    for card in html(source.url).select(".card-item"):
        venue = source.venues.get(words(text(card, ".synopsis")))
        title = text(card, ".title a")
        if not venue or not title:
            continue
        label, hours = text(card, ".eventdate").rsplit(", ", 1)
        day = datetime.strptime(label, "%a, %b %d, %Y").date()
        if day.strftime("%a") != label[:3]:
            raise ValueError("Town notice weekday changed")
        status = "cancelled" if re.search("cancell?ed", text(card, ".title"), re.I) else "scheduled"
        entries.append(session(source, link(card, ".title a[href]", source.url), title, day,
                               hours, venue=venue, status=status))
    return calendar(entries, today)


def localhub(source, today):
    entries = []
    for card in html(source.url).select(".card-body"):
        anchor = card.select_one('a[href*="/calendar/event/"]')
        if not anchor:
            continue
        title = anchor.get_text(" ", strip=True).removesuffix("(Opens in a new tab)").strip()
        if not selected(source, title):
            continue
        label = " ".join(card.stripped_strings)
        match = re.search(r"(\w+day, \w+ \d{1,2})(?:st|nd|rd|th) "
                          r"(\d+:\d+ [ap]m - \d+:\d+ [ap]m) In Person (.+?) More Details", label, re.I)
        if not match:
            continue
        rooms = [v for room, v in source.venues.items() if words(match[3]).endswith(" " + room)]
        if len(rooms) == 1:
            entries.append(session(source, urljoin(source.url, anchor["href"]), title,
                                   library_day(match[1], today), match[2], venue=rooms[0]))
    return calendar(entries, today)


def page_text(url):
    return " ".join(html(url).get_text(" ", strip=True).replace("\u200b", "").split())


def arlington_drama(source, today):
    entries = []
    # Each production follows a season date range and ends with a ticket link.
    for block in page_text(source.url).split("BUY TICKETS"):
        title = next((name for name in source.include_titles if name.casefold() in block.casefold()), "")
        if not title:
            continue
        for label, hours in re.findall(r"(\w+day, \w+ \d+, \d{4}), at (\d+(?::\d+)? [ap]m)", block, re.I):
            day = datetime.strptime(label, "%A, %B %d, %Y").date()
            if day.strftime("%A") != label.split(",")[0]:
                raise ValueError("Performance weekday changed")
            entries.append(session(source, source.url, title, day, hours))
    return calendar(entries, today)


def bur_run(source, today):
    page = page_text(source.url)
    match = re.search(r"The Bur-Run, Monday nights at (\d+:\d+pm) in Kenney Park, Davis Square", page)
    if (not match or "free and open to all" not in page or "reflective" not in page.lower()
            or re.search(r"\b(cancel\w*|except\w*|no run|suspended|postpon\w*)\b", page, re.I)):
        raise ValueError("Review Monday run schedule and exceptions")
    monday = today + timedelta(days=-today.weekday() % 7)
    return calendar([session(source, source.url, "Bur-run", monday + timedelta(weeks=i), match[1],
                             price="Free", description="Reflective gear is required. Meet in Kenney Park.")
                     for i in range(4)], today)



def civic_cards(source, today):
    venue, = source.venues.values()
    entries = []
    for anchor in html(source.url).select('a[id^="eventTitle_"][href]'):
        card = anchor.find_parent("li")
        title = anchor.get_text(" ", strip=True).removeprefix(venue.name + ": ")
        if not selected(source, title):
            continue
        street = text(card, "[itemprop=streetAddress]").removesuffix(" and Zoom")
        if (street_key(street) != street_key(venue.street)
                or words(text(card, "[itemprop=addressLocality]")) != words(venue.town)):
            continue
        label = " ".join(text(card, ".date").split())
        day, hours = label.rsplit(", ", 1)
        start = datetime.fromisoformat(text(card, "[itemprop=startDate]"))
        row = session(source, urljoin(source.url, anchor["href"]), title,
                      datetime.strptime(day, "%B %d, %Y").date(), hours, venue=venue)
        if start.isoformat(timespec="minutes") != f"{row.start_date}T{row.start_time}":
            raise ValueError("Meeting notice disagrees with embedded date")
        entries.append(row)
    return calendar(entries, today)


def grange(source, today):
    entries = []
    for card in html(source.feed or source.url).select("li.event"):
        title = text(card, ".title.confirmed").replace("–", "-")
        if not title or not selected(source, title):
            continue
        if not re.fullmatch(r"Guiding Star Grange, 401 Chapman St, Greenfield,? MA( 01301, USA)?", text(card, ".location")):
            continue
        day, = [date.fromisoformat(c[1:]) for c in card["class"] if re.fullmatch(r"d\d{8}", c)]
        row = session(source, source.feed or source.url, title, day, text(card, ".time_in_hover_block"))
        if "t" + row.start_time.replace(":", "") + "00" not in card["class"]:
            raise ValueError("Dance start disagrees with calendar")
        entries.append(row)
    return calendar(entries, today)


def clark_tours(source, today):
    links = [a["href"] for a in html(source.url).select('.details a[href^="/detail/"]')
             if selected(source, text(a, ".title")) or text(a, ".title") == "Exhibition Tour"]
    entries = []
    for url, doc in read_details(source.url, links, html):
        block = doc.select_one(".title_block")
        title = text(block, ".title")
        if not selected(source, title):
            continue
        venue = source.venues.get(words("Clark Art Institute " + text(block, ".venue")))
        if not venue:
            raise ValueError("Unconfirmed tour meeting place")
        day = datetime.strptime(text(block, ".date"), "%A, %B %d, %Y").date()
        terms = " ".join(doc.stripped_strings).partition("(See the Event Location Map)")[2].strip()
        if terms.startswith("Free with gallery admission."):
            price = "Included with gallery admission"
        elif terms.startswith("Free."):
            price = "Free"
        else:
            raise ValueError("Review tour admission")
        entries.append(session(source, url, title, day, text(block, ".time"), price=price, venue=venue))
    return calendar(entries, today)


def hamilton_hall(source, today):
    entries = []
    for label, title, hours in re.findall(
            r"(\w+ \d+, \d{4})—\(Signature event\) ([^,]+), (\d+:\d+-\d+:\d+pm)", page_text(source.url)):
        entries.append(session(source, source.url, title, datetime.strptime(label, "%B %d, %Y").date(), hours))
    return calendar(entries, today)


def theatre_three(source, today):
    links = [a["href"] for a in html(source.url).select('a[href^="/upcoming/"]')
             if a.get_text(strip=True).replace("'", "’") in source.include_titles]
    entries = []
    for url, page in read_details(source.url, links, page_text):
        title = page.partition(" - ")[2].partition(" Search this site")[0].replace("'", "’")
        if title == "Charlotte’s Web":
            rule = re.search(r"Based on the book by E\.B\. White (\w+) ([\d, &]+), (\d{4}) Auditions", page)
            if not rule:
                raise ValueError("Review children's performance dates")
            for number in re.findall(r"\d+", rule[2]):
                day = datetime.strptime(f"{rule[1]} {number} {rule[3]}", "%B %d %Y").date()
                entries.append(schedule_entry(source, url, title, day))
            continue
        # Each list of weekdays shares the year and curtain time printed at its end.
        group = r"((?:\w+day\s*, \w+ \d+[ ;&]*)+), (\d{4}) at (\d+(?::\d+)? [ap]\.m\.)"
        for dates, year, hours in re.findall(group, page):
            for weekday, label in re.findall(r"(\w+day)\s*, (\w+ \d+)", dates):
                day = datetime.strptime(f"{label} {year}", "%B %d %Y").date()
                if weekday != day.strftime("%A"):
                    raise ValueError("Performance weekday changed")
                entries.append(session(source, url, title, day, hours))
    return calendar(entries, today)


def batavia_depot(source, today):
    entries = []
    for program in html(source.url).select("batavia-accordion"):
        if not program.get_text(" ", strip=True).startswith("Into the Vault: Hidden Treasures Tour 144401"):
            continue
        for row in program.select(".programs-accordion-table-body-row"):
            rule = re.fullmatch(r"W (.+?) (\d+/\d+/\d{4}) -\2 Callahan Community Center "
                                r"(\$\d+)\.00 Available Register", " ".join(row.stripped_strings))
            if rule:
                day = datetime.strptime(rule[2], "%m/%d/%Y").date()
                entries.append(session(source, source.url, "Into the Vault: Hidden Treasures Tour", day,
                                       rule[1], price=rule[3], ticket=link(row, "a[href]", source.url)))
    return calendar(entries, today)


def berkshire_museum(source, today):
    links = [a["href"] for a in html(source.url).select("a[href]")
             if any(a.get_text(" ", strip=True).startswith(title + " event ") for title in source.include_titles)]
    entries = []
    for url, page in read_details(source.url, links, page_text):
        rule = re.search(r"Dates (\w+ \d+, \d{4}) Times (.+?) Tickets Tickets Location (.+?) Perfect For", page)
        if not rule:
            raise ValueError("Missing museum session details")
        title, = [name for name in source.include_titles if name in page.partition("Dates ")[0]]
        venue = source.venues[words(rule[3].replace("&", "and"))]
        entries.append(session(source, url, title, datetime.strptime(rule[1], "%B %d, %Y").date(),
                               rule[2], venue=venue))
    return calendar(entries, today)


def danvers_art(source, today):
    page = page_text(source.url)
    entries = []
    demo = re.search(r"Sarah Milton Abstract Painting (\w+ \d+, \d{4}) (\d+:\d+AM) at the DAA", page)
    if demo:
        entries.append(session(source, source.url, "Abstract Painting",
                               datetime.strptime(demo[1], "%B %d, %Y").date(), demo[2]))
    course = re.search(r"Watercolor Essentials Instructor: [^.]+?Drop in fee: (\$\d+) Thursdays "
                       r"September [^.]+?December (\d+) and (\d+)\. Thursdays, (\d+:\d+-\d+:\d+ pm)", page)
    if course:
        # Only the two verified December drop-ins of this fall series.
        for number in course.groups()[1:3]:
            day = date(2026, 12, int(number))
            if day.weekday() != 3:
                raise ValueError("Watercolor class weekday changed")
            entries.append(session(source, source.url, "Watercolor Essentials", day, course[4],
                                   price=course[1] + " drop-in"))
    return calendar(entries, today)


def rutland_library(source, today):
    links = [a["href"] for a in html(source.url).select("a[href]")
             if a["href"].endswith(("/salty-seniors-book-group", "/teen-advisory-board"))]
    entries = []
    # These pages omit the year. Limit them to the reviewed 2026 holiday edition.
    for url, page in read_details(source.url, links, page_text):
        if url.endswith("/salty-seniors-book-group"):
            if "last Wednesday of every month at 1:00" not in page:
                raise ValueError("Review book group hours")
            for number in re.findall(r"On December (\d+)th, the group will meet to discuss [^.]+\.", page):
                day = date(2026, 12, int(number))
                if day.weekday() == 2 and day.day > 24:
                    entries.append(session(source, url, "Salty Seniors Book Group", day, "1pm"))
        elif "All pizza and game nights are from 6-7:30" in page:
            dates = page.partition("Pizza and game nights are returning.")[2].partition("All pizza")[0]
            for number in re.findall(r"December (\d+)th", dates):
                entries.append(session(source, url, "Pizza and Game Night", date(2026, 12, int(number)), "6-7:30pm"))
    return calendar(entries, today)


def campus_pages(source, today):
    entries = []
    for url, doc in read_details(source.url, source.event_pages, html):
        for node in doc.select('script[type="application/ld+json"]'):
            data = json.loads(node.string)
            for event in data if isinstance(data, list) else [data]:
                if event.get("@type") != "Event":
                    continue
                title = event["name"]
                location = event["location"]["name"]
                venue = source.venues.get(words(f"{title} {location}"))
                if not venue:
                    raise ValueError("Review changed campus program or room")
                start = event["startDate"]
                end = event.get("endDate", "")
                # Athletics calendars reserve a block even when the game has no fixed finish.
                if "T" not in end or source.id == "bc-public-games" or "Kendall Sports" in location:
                    end = None
                status = {"EventScheduled": "scheduled", "EventCancelled": "cancelled"}[
                    event["eventStatus"].rsplit("/", 1)[-1]]
                entries.append(schedule_entry(source, url, title, start, end=end, venue=venue, status=status))
    return calendar(entries, today)


def unh_home_games(source, today):
    doc = html(source.url)
    season = re.match(r"(\d{4})-(\d\d) (Men|Women)'s (?:Ice )?(Hockey|Basketball) Schedule", text(doc, "title"))
    if not season or (int(season[1]) + 1) % 100 != int(season[2]):
        raise ValueError("Check athletics season")
    venue, = source.venues.values()
    entries = []
    for card in doc.select(".s-game-card"):
        if text(card, ".s-stamp__text") != "vs":
            continue
        info = text(card, ".s-game-card__header__team-event-info")
        if "Durham, N.H." not in info or venue.name not in info:
            continue
        opponent = text(card, 'a[data-test-id$="team-opponent-link"]')
        team = opponent or info.partition(venue.name)[0].strip()
        if team.upper() in {"TBD", "TBA", "BYE"} or re.search(r"\b(private|neutral site|closed scrimmage)\b", card.text, re.I):
            continue
        label = text(card, ".s-game-card__header__game-score-time")
        match = re.fullmatch(r"(\w{3}) (\d+) \((\w{3})\) (\d+(?::\d+)? [AP]M)", label)
        if not match or not team or re.search(r"\bcancell?ed\b|postponed", card.text, re.I):
            continue
        year = int(season[1]) + (match[1] in ("Jan", "Feb", "Mar", "Apr", "May", "Jun"))
        day = datetime.strptime(f"{match[1]} {match[2]} {year}", "%b %d %Y").date()
        if match[3] != day.strftime("%a"):
            raise ValueError("Game date disagrees with weekday")
        title = f"UNH {season[3]}’s {season[4]} vs. {team}"
        entries.append(session(source, source.url, title, day, match[4], venue=venue,
                               description="Home game. Check UNH Athletics for ticket availability."))
    return calendar(entries, today)


def nh_first_day(source, today):
    doc = html(source.url)
    page = " ".join(doc.get_text(" ", strip=True).split())
    edition = re.search(r"On January 1, (\d{4}), enjoy a self-guided hike", page)
    if not edition:
        raise ValueError("Check First Day Hike edition")
    parks = [" ".join(a.get_text(" ", strip=True).split()) for a in doc.select("section.generic-text a[href]")
             if "State Park" in a.text]
    entries = []
    for index, name in enumerate(parks):
        venue = source.venues.get(words(name.removesuffix(" - HQ")))
        if not venue:
            continue
        section = page.partition(name)[2]
        if index + 1 < len(parks):
            section = section.partition(parks[index + 1])[0]
        address = re.search(r"Address: ([^,]+), (\w+),? NH ", section)
        times = re.search(r"Event begins at (\d+:\d+pm) and ends at (\d+:\d+pm)", section)
        if (not address or not times or street_key(address[1]) != street_key(venue.street)
                or words(address[2]) != words(venue.town)):
            raise ValueError("Review hike location or hours")
        entries.append(session(source, source.url, "First Day Hike at " + venue.name,
                               date(int(edition[1]), 1, 1), times[1] + "-" + times[2], venue=venue))
    return calendar(entries, today)


def whitinsville_concert(source, today):
    page = page_text(source.url)
    match = re.search(r"WHEN : (\w+ \d+, \d{4}) TIME : (\d+:\d+PM) WHERE : Valley Chapel "
                      r"\| 14 Hunter Rd\. \| Uxbridge, MA Free and open to the public!", page)
    if not match or "Christmas Concert" not in page:
        raise ValueError("Review concert date, location and admission")
    day = datetime.strptime(match[1], "%B %d, %Y").date()
    return calendar([session(source, source.url, "Whitinsville Christian School Christmas Concert",
                             day, match[2], venue=source.venues["valley chapel"], price="Free")], today)


def armory_concert(source, today):
    venue, = source.venues.values()
    title = "West Mass Brass Annual Holiday Concert"
    page = page_text(source.feed)
    rule = re.search(title + r" Springfield Armory National Historic Site (\w+ \d+, \d{4}) at "
                     r"(\d+:\d+ PM) Free .+?on (\w+day, \w+ \d+) from (\d+:\d+pm-\d+:\d+pm), performed by West Mass Brass", page)
    if not rule:
        raise ValueError("Check concert program and admission")
    day = datetime.strptime(rule[1], "%b %d, %Y").date()
    row = session(source, source.feed, title, day, rule[4], price="Free", venue=venue)
    if (day.strftime("%A, %B %d") != rule[3]
            or row.start_time != datetime.strptime(rule[2], "%I:%M %p").strftime("%H:%M")):
        raise ValueError("Concert header and description disagree")
    return calendar([row], today)


ADAPTERS = {
    "armory-concert": armory_concert,
    "campus-pages": campus_pages, "unh-home-games": unh_home_games,
    "nh-first-day": nh_first_day, "whitinsville-concert": whitinsville_concert,
    "town-notices": town_notices, "town-grid": town_grid, "engaged-patrons": engaged_patrons,
    "assabet-list": assabet_list, "mec-library": mec_library, "simple-calendar": simple_calendar,
    "acton-art": acton_art, "guthrie-programs": guthrie_programs, "carle-after-dark": carle_after_dark,
    "localhub": localhub, "town-cards": town_cards, "arlington-drama": arlington_drama,
    "bur-run": bur_run, "civic-cards": civic_cards, "grange": grange,
    "clark-tours": clark_tours, "hamilton-hall": hamilton_hall, "theatre-three": theatre_three,
    "batavia-depot": batavia_depot, "berkshire-museum": berkshire_museum,
    "danvers-art": danvers_art, "rutland-library": rutland_library,
}
