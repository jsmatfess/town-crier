"""Explicit seasonal dates, including winter schedules that cross New Year."""

import json
import re
from datetime import date, datetime, timedelta

from .feed_common import html, read_details, text
from .html_feeds import calendar, page_text, session
from .model import street_key, words
from .workshop_feeds import schedule_entry


def require(pattern, page):
    match = re.search(pattern, page, re.I)
    if not match:
        raise ValueError("Seasonal calendar changed. Review dates and exceptions.")
    return match


def days(first, last, step=1):
    if not 0 <= (last - first).days <= 210:
        raise ValueError("Unexpected season length")
    return (first + timedelta(days=i) for i in range(0, (last - first).days + 1, step))


def winter_day(year, month, number, weekday):
    month = datetime.strptime(month[:3], "%b").month
    day = date(year + (month < 7), month, int(number))
    if day.weekday() != weekday:
        raise ValueError("Season date and weekday disagree")
    return day


def winter_market(source, today):
    page = page_text(source.url)
    title, = source.include_titles
    dates = []
    if source.id == "ma-hopkintonwintermarket-nature":
        # The FAQ omits years. Bind this edition to the verified winter and check all Sundays.
        rule = require(r"98 Hayden Rowe St.*?every Sunday (10am-2pm) from (\w+) (\d+) through "
                       r"(\w+) (\d+)\. There will be no market on (\w+) (\d+)\.", page)
        first, last, closed = [winter_day(2026, rule[i], rule[i+1], 6) for i in (2, 4, 6)]
        dates = [d for d in days(first, last, 7) if d != closed]
        hours = rule[1]
    elif source.id == "ma-hinghamwintermarket-nature":
        rule = require(r"(\d{4}) Winter Market Returns (\w+) (\d+) - (\w+) (\d+) "
                       r"You can shop the farmers market in the winter too! Stock up each Saturday "
                       r"\(from10-1\), January- March at the Wompatuck State Park Visitors Center", page)
        first, last = [winter_day(int(rule[1])-1, rule[i], rule[i+1], 5) for i in (2, 4)]
        dates = days(first, last, 7)
        hours = "10am-1pm"
    elif source.id == "ma-easthamptonwinter-westcomm":
        rule = require(r"WINTER MARKET (\d{4})/(\d{4}) Sundays 10-2 Weekly (\w+) (\d+) - "
                       r"(\w+) (\d+) ([\w, /]+) Inside Eastworks: 116 Pleasant St", page)
        year = int(rule[1])
        if year + 1 != int(rule[2]):
            raise ValueError("Unexpected market years")
        dates.extend(days(winter_day(year, rule[3], rule[4], 6), winter_day(year, rule[5], rule[6], 6), 7))
        for group in rule[7].split(" / "):
            month, numbers = group.split(" ", 1)
            dates.extend(winter_day(year, month, day, 6) for day in numbers.split(", "))
        hours = "10am-2pm"
    elif source.id == "ma-forestparkwintermarket-nature":
        rule = require(r"(\d{4}) - (\d{4}) WINTER SEASON The following Saturdays, (10am - 2pm): "
                       r"(.+?) Summer Season:", page)
        if int(rule[1]) + 1 != int(rule[2]) or "200 Trafton Road" not in page:
            raise ValueError("Check market season and venue")
        hours = rule[3]
        for month, a, b in re.findall(r"([A-Za-z]+) (\d{1,2}) & (\d{1,2})\b", rule[4]):
            dates.extend(winter_day(int(rule[1]), month, number, 5) for number in (a, b))
    else:
        if source.id == "ma-greenfieldwintermarket-nature":
            rule = require(r"Greenfield Public Library from (10:00am-1:00pm) on the following dates: "
                           r"(.+?) Our Mission", page)
            year, hours, schedule = 2026, rule[1], rule[2]
        elif source.id == "ma-pittsfieldwinter-westcomm":
            rule = require(r"(\d{4}) Indoor Season Second Saturdays of the Month \| (9AM - 1PM) "
                           r"(.+?) The Common Room, Zion Lutheran Church 74 First Street", page)
            year, hours, schedule = int(rule[1]), rule[2], rule[3]
        else:
            raise ValueError("Unknown winter market")
        dates = [winter_day(year, month, number, 5) for month, number in
                 re.findall(r"([A-Za-z]+) (\d{1,2})(?:th|st|nd|rd)?\b", schedule)]
    return calendar([session(source, source.url, title, day, hours) for day in dates], today)


def berkshire_grown(source, today):
    page = page_text(source.url)
    entries = []
    for venue in source.venues.values():
        label = re.escape(venue.street).replace("Street", "St(?:reet)?")
        rule = require(label + r",? " + venue.town + r", MA (10 AM – 1 PM) (.+?) Vendor List", page)
        for label in re.findall(r"\w{3} \d{1,2}, \d{4}", rule[2]):
            entries.append(session(source, source.url, "Berkshire Grown Winter Farmers Market",
                                   datetime.strptime(label, "%b %d, %Y").date(), rule[1], venue=venue))
    return calendar(entries, today)


def marketspread(source, today):
    doc = html(source.feed)
    data = json.loads(doc.select_one('script[type="application/ld+json"]').string)

    def check(address):
        if (street_key(address["streetAddress"]) != street_key(source.venue.street)
                or words(address["addressLocality"]) != words(source.venue.town)
                or address["addressRegion"] != source.venue.state):
            raise ValueError("Market location changed")

    check(data["address"])
    entries = []
    if "event" in data:
        for event in data["event"]:
            check(event["location"]["address"])
            if not event["eventAttendanceMode"].endswith("/OfflineEventAttendanceMode"):
                continue
            status = {"EventScheduled": "scheduled", "EventCancelled": "cancelled"}[
                event["eventStatus"].rsplit("/", 1)[-1]]
            entries.append(schedule_entry(source, source.feed, event["name"], event["startDate"],
                                          end=event["endDate"], status=status))
    else:
        page = " ".join(doc.stripped_strings)
        for label, year, hours in re.findall(
                r"Saturday \w+ \d+ · (\w+ \d+) – \1, (\d{4}) (\d+:\d+ AM – \d+:\d+ PM)", page):
            day = datetime.strptime(f"{label} {year}", "%b %d %Y").date()
            if day.weekday() != 5:
                raise ValueError("Market weekday changed")
            entries.append(session(source, source.feed, source.include_titles[0], day, hours))
    return calendar(entries, today)


def east_derry(source, today):
    page = page_text(source.url)
    rule = require(r"Upper Village Hall Date Caller Intro Workshop--(\d+:\d+pm) Dance-- "
                   r"\d+:\d+-(\d+:\d+pm) Come dance with us! (\d{4})-(\d{4}) Season (.+?) \*", page)
    if int(rule[3]) + 1 != int(rule[4]):
        raise ValueError("Invalid dance season")
    entries = []
    for month, number, caller in re.findall(r"([A-Z][a-z]{2,3}) (\d{1,2}) (.*?)(?= [A-Z][a-z]{2,3} \d+ |$)", rule[5]):
        if re.search(r"no dance|cancel|postpon", caller, re.I):
            continue
        day = winter_day(int(rule[3]), month, number, 4)
        entries.append(session(source, source.url, "East Derry Contra Dance", day, f"{rule[1]}-{rule[2]}"))
    return calendar(entries, today)


def bright_nights(source, today):
    doc = html(source.url)
    page = " ".join(doc.get_text(" ", strip=True).split())
    label = r"(\w+ \d+, \d{4})"
    season = require(r"Dates \w+, " + label + r" through \w+, " + label +
                     r" Closed \w+, November 30 and \w+, December 1, 2026 Rates", page)
    first, last = [datetime.strptime(value, "%B %d, %Y").date() for value in season.groups()]
    require(r"Holidays include Thanksgiving Christmas Eve Christmas Day New Year's Eve New Year's Day", page)
    hours = dict(re.findall(r"(\w+)\*? (\d+:\d+ pm - \d+:\d+ pm)", page.split("BUY TICKETS HOURS")[-1]))
    ticket = doc.select_one('a[href^="https://brightnights.ticketspice.com/bright-nights-at-forest-park-"]')["href"]
    rates = {}
    for amount, fee, begin, end in re.findall(
            r"(?:General Admission|After Christmas Sales) \$(\d+) per car plus \$(\d+) ticket fee "
            + label + " - " + label, page.partition("Oversized Vehicles")[0]):
        for day in days(datetime.strptime(begin, "%B %d, %Y").date(), datetime.strptime(end, "%B %d, %Y").date()):
            if day in rates:
                raise ValueError("Overlapping car rates")
            rates[day] = "$" + str(int(amount) + int(fee)) + " per car including fee"
    entries = []
    for day in days(first, last):
        if day in (date(2026, 11, 30), date(2026, 12, 1)):
            continue
        holiday = ((day.month, day.day) in {(12, 24), (12, 25), (12, 31), (1, 1)}
                   or day.month == 11 and day.weekday() == 3 and 22 <= day.day <= 28)
        entries.append(session(source, source.url, "Bright Nights at Forest Park", day,
                               hours["Holidays" if holiday else day.strftime("%A")],
                               price=rates[day], ticket=ticket))
    return calendar(entries, today)


def look_park(source, today):
    page = page_text(source.url)
    rule = require(r"Santa’s Trains at Look Park December (\d+)-(\d+), (\d+)-(\d+), "
                   r"4 p\.m\.-8 p\.m\. daily, Christmas Eve 9 a\.m\.- 12 p\.m\. The Garden House", page)
    quiet = require(r"low sensory Holiday experience, please join us on the (\d+)nd from "
                    r"3 pm-4 pm or the morning of the 24th from 9am till noon", page)
    # This undated page was verified for the December 2026 edition only.
    title = "Santa’s Trains at Look Park"
    entries = []
    for start, end in ((rule[1], rule[2]), (rule[3], rule[4])):
        for day in days(date(2026, 12, int(start)), date(2026, 12, int(end))):
            entries.append(session(source, source.url, title, day, "4pm-8pm"))
    for number, hours in ((int(quiet[1]), "3pm-4pm"), (24, "9am-12pm")):
        entries.append(session(source, source.url, title + " — Low Sensory Session", date(2026, 12, number), hours))
    return calendar(entries, today)


def petersham(source, today):
    page = page_text(source.url)
    year = int(require(r"Dec 1, (\d{4}) • \d+ min read", page)[1])
    if re.search(r"\b(except|cancelled|canceled|postponed|no story time|no lego)\b", page, re.I):
        raise ValueError("Check newsletter exceptions")
    entries = []
    for title in source.include_titles:
        if title in ("Story Time", "LEGO Club"):
            weekday = "Tuesday" if title == "Story Time" else "Friday"
            rule = require(re.escape(title) + rf" {weekday}s \| (\d+:\d+[-–]\d+:\d+ ?[ap]m)", page)
            for day in days(date(year, 12, 1), date(year, 12, 31)):
                if day.strftime("%A") == weekday and day.day != 25:
                    entries.append(session(source, source.url, title, day, rule[1]))
        else:
            match = re.search(re.escape(title) + r" (\w+day), Dec\s*,? (\d+) \| (\d+:\d+ - \d+:\d+ pm)", page)
            if match:
                day = date(year, 12, int(match[2]))
                if day.strftime("%A") != match[1]:
                    raise ValueError("Check newsletter weekday")
                entries.append(session(source, source.url, title, day, match[3]))
    return calendar(entries, today)


def pottery_terms(source, today):
    page = page_text(source.url)
    year = require(r"(\d{4}) Class Schedule & Pricing", page)[1]
    entries = []
    for term, start, end, price in re.findall(
            r"(Winter|Spring|Summer|Fall|Holiday) \((\w+ \d+) – (\w+ \d+)\) \d+ weeks – (\$\d+)\b", page):
        day = datetime.strptime(f"{start} {year}", "%B %d %Y").date()
        entries.append(schedule_entry(source, source.url, term + " Pottery Term Begins", day, price=price,
                                      description=f"Term enrollment for weekly classes from {start} through {end}."))
    return calendar(entries, today)


def concord_skating(source, today):
    page = page_text(source.url)
    year = int(require(r"Fall & Winter \d{4} - (\d{4})", page)[1])
    rule = require(r"SESSION 2 (\w+ \d+) - (\w+ \d+) Basic Beginner Saturday, "
                   r"(\d+:\d+ - \d+:\d+ a\.m\.) 317292-1 317292-2", page)
    first, last = [datetime.strptime(f"{label} {year}", "%B %d %Y").date() for label in rule.groups()[:2]]
    if first.weekday() != 5 or (last-first).days != 35:
        raise ValueError("Review six-week session")
    return calendar([session(source, source.url, "Learn-to-Skate Basic Beginner (6-week session)", day, rule[3])
                     for day in days(first, last, 7)], today)


def warren_library(source, today):
    page = page_text(source.url)
    entries = []
    for block in re.split(r"\b(?=\d{4} \w+ \d+ – )", page):
        if not block[:4].isdigit():
            continue
        for label, weekday, hours, title, place in re.findall(
                r"(\w+ \d+) – (\w+day) (\d+:\d+ [AP]M) – (.+?) – "
                r"(Warren Public Library|The Centered Place \(286 Bridge St\., Warren\))", block):
            day = datetime.strptime(f"{label} {block[:4]}", "%B %d %Y").date()
            if day.strftime("%A") != weekday:
                raise ValueError("Library weekday changed")
            venue = source.venue if place == "Warren Public Library" else source.venues["studio"]
            entries.append(session(source, source.url, title, day, hours, venue=venue))
    return calendar(entries, today)


def heel_and_toe(source, today):
    doc = html(source.url)
    require(r"Jazzercise 32 Hayward St\. Manchester NH", " ".join(doc.stripped_strings))
    entries = []
    for row in doc.select("tr"):
        cells = [" ".join(c.stripped_strings) for c in row.find_all("td", recursive=False)]
        if not cells or not re.fullmatch(r"\w+ \d+, \d{4}", cells[0]):
            continue
        day = datetime.strptime(cells[0], "%B %d, %Y").date()
        entries.append(session(source, source.url, "Heel and Toe Square Dance", day, cells[-1]))
    course = page_text(source.feed)
    hours = require(r"Wednesday nights (\d+:\d+PM - \d+:\d+ PM)", course)[1]
    day = datetime.strptime(require(r"Next Class Starts (\w+ \d+, \d{4})", course)[1], "%B %d, %Y").date()
    if day.weekday() != 2:
        raise ValueError("Check class weekday")
    entries.append(session(source, source.feed, "Mainstream Square Dance Class – First Session", day, hours))
    return calendar(entries, today)


def salem_playhouse(source, today):
    links = [a["href"] for a in html(source.url).select("a[href]") if a.get_text(strip=True) in source.include_titles]
    entries = []
    for url, page in read_details(source.url, links, page_text):
        title = page.partition(" | ")[0]
        rule = require(r"Performances\s*: (.+?), (\d{4}) Time\s*: (\d+:\d+ PM|To Be Announced) "
                       r"Location\s*: Bolles Hall at Salem Playhouse", page)
        month = ""
        for part in re.split(r"(?:, & |, | & )", rule[1]):
            if " " in part:
                month, part = part.split()
            day = datetime.strptime(f"{month} {part} {rule[2]}", "%B %d %Y").date()
            if rule[3] == "To Be Announced":
                entries.append(schedule_entry(source, url, title, day))
            else:
                entries.append(session(source, url, title, day, rule[3]))
    return calendar(entries, today)


def groton_hill(source, today):
    doc = html(source.url)
    links = [a["href"] for a in doc.select("a.wpem-event-action-url[href]")
             if text(a, ".wpem-heading-text") in (*source.include_titles, "Joel Ross")]
    links.extend(a["href"] for a in doc.select('a[href$="/school/ensemble-concerts/"]'))
    entries = []
    seen = set()

    def add(title, day, hour, hall):
        venue = source.venue if hall == "Concert Hall" else source.venues["meadow hall"]
        row = session(source, url, title, day, hour, venue=venue)
        identity = (title, day, row.start_time, hall)
        if identity not in seen:
            seen.add(identity)
            entries.append(row)

    for url, detail in read_details(source.url, links, html):
        page = " ".join(detail.get_text(" ", strip=True).split())
        if url.endswith("/school/ensemble-concerts/"):
            for title in source.include_titles:
                for label, hour, hall in re.findall(re.escape(title) + r" \w+day, (\d+/\d+/\d+) at "
                                                    r"(\d+(?::\d+)?pm) (Concert Hall|Meadow Hall)", page):
                    add(title, datetime.strptime(label, "%m/%d/%y").date(), hour, hall)
            continue
        start = require(r'"startDate"\s*:\s*"(\d{4}-\d\d-\d\d) (\d\d:\d\d):00"', str(detail))
        day = date.fromisoformat(start[1])
        rule = require(day.strftime("%b %d %a") + r" (\d+:\d+ [AP]M) (.+?) (Concert Hall|Meadow Hall)", page)
        if datetime.strptime(rule[1], "%I:%M %p").strftime("%H:%M") != start[2]:
            raise ValueError("Concert times disagree")
        title = rule[2]
        if title == "Joel Ross" and "special appearance by Groton Hill Wind Ensemble" in page:
            title = "Joel Ross with the Groton Hill Wind Ensemble"
        add(title, day, rule[1], rule[3])
        if "2 shows!" in page:
            second = require(r"2 shows! \d+(?::\d+)?pm and (\d+:\d+ pm) performances!", page)
            add(title, day, second[1], rule[3])
    return calendar(entries, today)


def chelmsford_market(source, today):
    page = page_text(source.url)
    rule = require(r"160 Pine Hill Road, Chelmsford, MA 01824 When Every Saturday, (10am to 1pm) "
                   r"Season runs through (\w+ \d+, 2027)", page)
    last = datetime.strptime(rule[2], "%B %d, %Y").date()
    if last.weekday() != 5 or re.search(r"no market|market (?:closed|cancelled|canceled)", page, re.I):
        raise ValueError("Check market exceptions")
    # The page gives only an end. Keep the verified opening bound and holiday gap.
    return calendar([session(source, source.url, "Chelmsford Winter Farmers Market", day, rule[1])
                     for day in days(date(2026, 12, 19), last, 7) if day != date(2026, 12, 26)], today)


def elgin_theatre(source, today):
    page = page_text(source.url)
    require(r"Elgin Art Showcase \| 220 DuPage Street", page)
    hours = require(r"Friday and Saturday at (\d+:\d+ PM) and Sunday at (\d+:\d+ PM)", page)
    title, = source.include_titles
    rule = require(re.escape(title) + r" (\w+) (\d+) to (\d+), (\d{4}) Elgin Art Showcase", page)
    first, last = [datetime.strptime(f"{rule[1]} {day} {rule[4]}", "%B %d %Y").date()
                   for day in (rule[2], rule[3])]
    return calendar([session(source, source.url, title, day, hours[2 if day.weekday() == 6 else 1])
                     for day in days(first, last) if day.weekday() >= 4], today)


def bella_vita(source, today):
    page = page_text(source.url)
    require(r"859 Hanover Street, Eastside Plaza, Manchester, NH", page)
    # The solo and couple ticket cards both describe one event.
    label = r"Social (\w+day, \w+ \d+, \d{4}) • (8:00 PM) Silver & Gold Year End Gala"
    cards = re.findall(label, page)
    if len(cards) != 2 or cards[0] != cards[1] or page.count("8 PM to midnight") != 2:
        raise ValueError("Review gala ticket times")
    price = require(r"Tickets - Solo ticket: (\$\d+) - Couple ticket: \$40\b", page)[1]
    day = datetime.strptime(cards[0][0], "%A, %B %d, %Y").date()
    return calendar([session(source, source.url, source.include_titles[0], day, "8pm-12am", price=price)], today)


def newburyport_art(source, today):
    page = page_text(source.url)
    drawing = require(r"Peter Kimmins Drawing Sessions Upcoming Schedule: .*?(\w+ \d+) – [^()–]+ "
                      r"\(final session of (\d{4})\) \((\d+:\d+ - \d+:\d+pm)\)", page)
    ornament = require(r"Ornament Decorating \(all materials provided\): Friday, (\w+ \d+)th "
                       r"\((\d+:\d+-\d+:\d+pm)\)", page)
    entries = []
    for title, label, hours, weekday in (("Peter Kimmins Drawing Session", drawing[1], drawing[3], 2),
                                         ("Ornament Decorating", ornament[1], ornament[2], 4)):
        day = datetime.strptime(f"{label} {drawing[2]}", "%B %d %Y").date()
        if day.weekday() != weekday:
            raise ValueError("Art session weekday changed")
        entries.append(session(source, source.url, title, day, hours))
    return calendar(entries, today)


ADAPTERS = {"winter-market": winter_market, "berkshire-grown": berkshire_grown,
            "marketspread": marketspread, "east-derry": east_derry, "bright-nights": bright_nights,
            "look-park": look_park, "petersham": petersham, "pottery-terms": pottery_terms,
            "concord-skating": concord_skating, "warren-library": warren_library,
            "heel-and-toe": heel_and_toe, "salem-playhouse": salem_playhouse, "groton-hill": groton_hill,
            "chelmsford-market": chelmsford_market, "elgin-theatre": elgin_theatre,
            "bella-vita": bella_vita, "newburyport-art": newburyport_art}
