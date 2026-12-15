"""Adapters for public calendars. Each returns listings with a known coverage window."""

import calendar
import json
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup
from icalendar import Calendar
import recurring_ical_events

from . import http
from .campus_feeds import public_campus, school_concert
from .community_feeds import (booklovers_gourmet, burren, capitol_center, dewey_hall, discovery_museum, events_manager,
                              great_american_beer_hall, nesfa, nh_first_day_hikes, rocketfusion)
from . import html_feeds, seasonal_feeds
from .http import PublisherBackoff, get, get_json, is_rate_limit
from .feed_common import (Snapshot, at, clock_time, date_on_page, dated_snapshot, eventbrite_booking_id,
                          eventbrite_registration_url, html, link, online_only, place, read_details, record,
                          registration_parameters, status_title, text, visible_price, workshop_times)
from .model import (EASTERN, THEATER_TOPICS, Venue, local_parts, plain, price_fields, source_listing_filter,
                    state_code, street_key, venue_hours_notice, venue_timezone, web_link, words)
from .theater_feeds import (american_repertory, arts_people, batavia_fine_arts, eventon_theater, lyric_stage,
                            north_shore_music_theatre, on_the_stage, paramount_calendar, umbrella_stage)
from .workshop_feeds import (arux_programs, bookthatapp, dated_schedule, daxko, essex_art_center, fareharbor, fooevents,
                             makeit_labs, occasion_sessions, placefull_calendar, rain_classes, recdesk_programs,
                             relentless_dragon, schedule_entry, third_space_kitchen)

WIX_EVENTS_APP = "140603ad-af8d-84a5-2c80-a0f60cb47351"


def farm_breakfast_seatings(ticket):
    # Ticket Tailor embeds a separate availability class and time range for each seating.
    page = get(ticket).decode("utf-8")
    page = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), page)
    slots = {}
    for block in re.findall(r"var time\s*=\s*\{([^{}]+)\}", page):
        state = re.search(r'\bclass:\s*"([^"]*)"', block)
        label = re.search(r'\bdate_string:\s*"([^"]+)"', block)
        if state and label:
            times = [clock_time(value) for value in re.findall(r"<var>([^<]+)</var>", label[1])]
            if len(times) == 2 and all(times):
                slots[times[0]] = (times[1], "sold out" if state[1] == "sold_out" else "scheduled")
    if set(slots) != {"08:30", "10:30"} or 'selectableDates["2026-12-13"]' not in page:
        raise ValueError("Could not verify the December 13 breakfast seatings")
    return slots


def tribe(source, today):
    through = today + timedelta(days=source.horizon_days)
    parts = urlsplit(source.feed or source.url)
    filters = parse_qs(parts.query)
    params = filters | {
        "start_date": (today - timedelta(days=14)).isoformat(), "end_date": through.isoformat(), "per_page": 100,
    }
    page = parts._replace(query=urlencode(params, doseq=True), fragment="").geturl()
    entries = []
    withdrawn = []
    seen = set()
    while page:
        if page in seen or len(seen) == 30 or urlsplit(page).netloc != parts.netloc:
            raise ValueError("Invalid or excessive events feed pagination")
        seen.add(page)
        payload = get_json(page)
        for item in payload["events"]:
            # The duplicate regional page gives Dec 7, while The Groton Inn lists Dec 18.
            if (source.id == "revolutionary-valley"
                    and item["url"] == "https://revolutionaryvalley.org/event/cheers-cheer-holiday-cocktail-reception-2/"):
                continue
            v = item.get("venue") or {}
            if isinstance(v, list):
                v = v[0]
            name = plain(v.get("venue"))
            street, town, state = v.get("address"), v.get("city"), v.get("stateprovince") or v.get("state")
            if source.id == "explore-new-bedford":
                # The Vault and Zeiterion list “M” with New Bedford, Century House with Acushnet.
                if state == "M" and town in {"New Bedford", "Acushnet"}:
                    state = "MA"
                if (name, street, town) == ("Gallery X", "169 William Street", "02740"):
                    town = "New Bedford"
            # Some event pages give a verified venue that is absent from the API row.
            fallback_label = name if v else plain(item["title"])
            fallback = source.venues.get(words(fallback_label), source.venue)
            if online_only(plain(item["title"]), name) and not street:
                continue
            address = ", ".join(plain(x) for x in (street, town, state) if x) if street else name
            venue = place(name, address, fallback, v.get("geo_lat"), v.get("geo_lng"))
            if town:
                venue = replace(venue, street=(venue.street or plain(street)) if street else "", town=plain(town),
                                state=state_code(plain(state)) or fallback.state)
            categories = [plain(c.get("name")) for c in item.get("categories", [])]
            if source.id == "salem-holiday-happenings" and set(categories) == {"Promotion"}:
                withdrawn.append(str(item["id"]))
                continue
            labels = categories + [plain(tag.get("name")) for tag in item.get("tags", [])]
            tags = " ".join(labels)
            topics = {words(label) for label in labels}
            listing_source = replace(source, category="Theater") if source.official and topics & THEATER_TOPICS else source
            screening = "Arts & culture" if set(map(words, categories)) & {"film", "film screening", "cinema", "movies"} else None
            start, end = item["start_date"], item.get("end_date", "")
            if (source.id == "harvard-square-events" and item.get("all_day")
                    and item["url"] == "https://harvardsquare.com/event/mexodus/"
                    and start.startswith("2026-12-04") and end.startswith("2027-01-10")):
                # A.R.T. supplies the individual curtains for this run.
                continue
            if (source.id == "explore-new-bedford" and item["url"] in {
                    "https://explorenewbedford.org/event/figure-drawing-open-studio-2/2026-12-11/",
                    "https://explorenewbedford.org/event/figure-drawing-open-studio-2/2026-12-25/"}):
                # The museum lists December 4 and 18 only, every other Friday.
                continue
            if (source.id, item["url"]) in {
                    ("longy-school", "https://longy.edu/calendar/unsilent-night-2026/"),
                    ("harvard-square-events", "https://harvardsquare.com/event/unsilent-night-at-harvard-square/")}:
                venue = Venue("Harvard Square", "Palmer Street & Church Street", "Cambridge")
            title, status = item["title"], "scheduled"
            price, ticket, doors = item.get("cost"), item.get("website", ""), ""
            if source.id == "ma-edithwharton-westcomm" and plain(title) in source.include_titles:
                if price != "$20" or "suggested donation of $20/per person" not in plain(item.get("description")):
                    raise ValueError("Review The Mount's donation terms")
                price = "$20 suggested donation"
            if source.id == "ma-chpberkshires-westcomm" and venue.key != source.venue.key:
                continue
            if source.id == "ma-uccofconway-westcomm":
                if (street_key(name) != street_key(source.venue.street) or street
                        or town != source.venue.town or venue.state != source.venue.state
                        or date.fromisoformat(start[:10]).weekday() != 6):
                    continue
                venue = source.venue
            if source.id == "ma-learn2cope-community":
                # Only the reviewed town-named series at its confirmed support center.
                center = source.venues.get(words(name))
                if not center or title != center.town or venue.town != center.town or venue.state != center.state:
                    continue
                address = venue.street
                if title == "Gloucester" and address == "11-15 Parker St. Suite 212":
                    address = "11-15 Parker St"
                # Ipswich also publishes 8 am to 5 pm placeholders alongside evening meetings.
                hours = ("18:30", "20:00") if title == "Plymouth" else ("19:00", "20:30")
                if not end or (start[11:16], end[11:16]) != hours:
                    continue
                if street_key(address) != street_key(center.street):
                    continue
                title = f"Learn to Cope Family Support Meeting · {center.town}"
                venue = center
            if (source.id == "nh-massabesic-nature" and plain(title) in source.include_titles
                    and start[:10] >= today.isoformat()):
                # The public REST feed omits the RSVP widget and its live capacity.
                if urlsplit(item["url"]).hostname != urlsplit(source.url).hostname:
                    raise ValueError("Unexpected Massabesic event host")
                detail = html(item["url"])
                if detail.select_one(".tribe-tickets__rsvp-availability-no-stock"):
                    status = "sold out"
                if detail.select_one(".tribe-tickets__rsvp-actions-rsvp"):
                    ticket = item["url"]
            if source.id == "ma-berkshirelyric-westcomm" and ticket == "https://lyric.ludus.com/index.php?sections=events":
                # Each concert links its own Ludus checkout in the body.
                body = BeautifulSoup(item.get("description") or "", "html.parser")
                bookings = {a["href"] for a in body.select("a[href]")
                            if re.fullmatch(r"https://lyric\.ludus\.com/\d+", a["href"])}
                if len(bookings) == 1:
                    ticket = bookings.pop()
            if source.id == "nh-humane-society" and not price:
                if (item["url"] == "https://www.hsfn.org/event/polar-express-kids-holiday-party/"
                        and "free family-friendly event" in plain(item.get("description"))):
                    price = "Free with registration"
                if (start == "2026-12-19 09:00:00" and item["url"] == "https://www.hsfn.org/event/ugly-sweater-race/"
                        and (ticket or "").startswith("https://raceroster.com/events/2026/166102/")):
                    price = "Race registration $38.66–$44.16, ages 21+"
            if (source.id == "ma-norwoodhistoricalsociety-community" and start == end == "2026-12-13 13:00:00"
                    and item["url"] == "https://norwoodhistoricalsociety.org/event/madrigals-2026/"
                    and "Seating opens at 12:45" in plain(item.get("description"))):
                end, doors = "", "12:45"
            if source.id == "mechanics-hall":
                # The student matinee took school and group reservations only.
                if (start == "2026-12-10 10:30:00"
                        and item["url"] == "https://mechanicshall.org/event/student-matinee-pete-the-cat/"):
                    continue
                if title.endswith(" (SOLD OUT)"):
                    title, status = title.removesuffix(" (SOLD OUT)"), "sold out"
                opening = re.search(r"\bDoors(?: Open| & Bar)?:? (\d{1,2}:\d{2} ?[ap]m)\b",
                                    plain(item.get("description")), re.I)
                if opening:
                    doors = clock_time(opening[1])
                # These venue pages embed the box office below the ticket anchor.
                if start.startswith("2026-12-17") and item["url"] == "https://mechanicshall.org/event/boston-comedy-showcase/":
                    price, ticket = "$28", item["url"] + "#tickets"
                if start.startswith("2026-12-18") and item["url"] == "https://mechanicshall.org/event/solstice26/":
                    price, ticket, doors = "$59–$111", item["url"] + "#tickets", doors or "18:30"
                # The hall repeats last season's booking link and Sunday date in the body.
                pops = "https://mechanicshall.org/event/worcester-youth-orchestras-annual-family-holiday-pops-"
                if (start, item["url"]) in {
                        ("2026-12-19 16:00:00", pops + "first-performance/"),
                        ("2026-12-20 16:00:00", pops + "second-performance/")}:
                    ticket = "https://www.worcesteryouthorchestras.org/holidaypops.html"
                    description = plain(item.get("description")).replace("December 21 Performance", "December 20 Performance")
                    item = dict(item, description=description)
                if start.startswith("2026-12-27") and item["url"] in {
                        "https://mechanicshall.org/event/bm5pm26/", "https://mechanicshall.org/event/bm8pm26/"}:
                    price, ticket = "$50", item["url"] + "#tickets"
                # MASSCreative's dated checkout supersedes the hall's all-day save-the-date.
                if (start == "2027-01-28 00:00:00" and item.get("all_day")
                        and item["url"] == "https://mechanicshall.org/event/creative-sector-summit/"):
                    ticket = "https://www.eventbrite.com/e/creative-sector-summit-2027-tickets-2000523019203"
                    start, end = "2027-01-28 09:00:00", "2027-01-28 17:00:00"
                    description = plain(item.get("description")).partition("Tickets and More Information coming soon!")[0]
                    item = dict(item, all_day=False, description=description)
            if (source.id == "farmer-daves" and start.startswith("2026-12-12")
                    and ticket == "https://buytickets.at/farmerdaves/2411861"
                    and "$14.99 ticket" in plain(item.get("description"))):
                price = "$14.99 for one child and accompanying adult"
            if (source.id == "farmer-daves" and start == "2026-12-13 08:30:00"
                    and item["url"] == "https://www.farmerdaves.net/event/breakfast-with-santa/"
                    and "Seatings at 8:30am & 10:30am" in plain(item.get("description"))):
                if today > date(2026, 12, 13):
                    continue
                ticket = "https://www.tickettailor.com/events/farmerdaves/2411924/select-date"
                title = plain(title).removesuffix(" – SOLD OUT")
                for opening, (closing, availability) in farm_breakfast_seatings(ticket).items():
                    seating = f"2026-12-13T{opening}"
                    entries.append(record(listing_source, f"{item['id']}#{seating}", item["url"], title,
                                          seating, end=f"2026-12-13T{closing}", venue=venue,
                                          description=item["description"], hints=tags,
                                          ticket=ticket, status=availability,
                                          price="Ages 13+ $34.99, ages 2–12 $19.99, under 2 free"))
                continue
            if (source.id == "freedoms-way" and start.startswith("2026-12-11")
                    and item["url"] == "https://freedomsway.org/event/holiday-pops-in-concord-ma/"):
                # The organizer lists four separately ticketed curtains on the production page.
                organizer = "https://theumbrellaarts.org/production/holiday-pops"
                for curtain in ("2026-12-11T19:30", "2026-12-12T13:00", "2026-12-12T17:30", "2026-12-13T15:00"):
                    entries.append(record(listing_source, f"{item['id']}#{curtain}", organizer, item["title"],
                                          curtain, venue=venue, description=item.get("description"),
                                          hints=tags, price=item.get("cost"), ticket=organizer))
                continue
            # The studio's December 10 announcement gives a two-hour morning session.
            if item["url"] == "https://expressitarts.com/event/age-10-to-adults-14/" and end == "2026-12-10 23:30:00":
                end = "2026-12-10 11:30:00"
            if item.get("all_day"):
                start, end = start[:10], end[:10]
            entries.append(record(listing_source, item["id"], item["url"], title, start, end=end, venue=venue,
                                  description=item.get("description"), hints=tags, price=price, doors=doors,
                                  ticket=ticket, category=screening, status=status))
        page = payload.get("next_rest_url")
        if page and filters:
            next_page = urlsplit(page)
            # The publisher's pagination link can omit the original category filter.
            query = parse_qs(next_page.query) | filters
            page = next_page._replace(query=urlencode(query, doseq=True), fragment="").geturl()
    return Snapshot(tuple(entries), through, withdrawn_keys=tuple(withdrawn))


def structured_data(doc):
    for tag in doc.select('script[type="application/ld+json"]'):
        try:
            yield json.loads(tag.get_text())
        except ValueError:
            continue


def schema_events(doc):
    def event_nodes(value):
        if isinstance(value, list):
            for node in value:
                yield from event_nodes(node)
        elif isinstance(value, dict):
            types = value.get("@type")
            types = [types] if isinstance(types, str) else types if isinstance(types, list) else []
            if "startDate" in value and any(isinstance(kind, str) and
                    (kind.endswith(("Event", "/Festival")) or kind == "Festival") for kind in types):
                yield value
            for key in ("@graph", "mainEntity", "itemListElement", "item", "subEvent"):
                yield from event_nodes(value.get(key))

    for payload in structured_data(doc):
        yield from event_nodes(payload)


def cahoon_admission(ticket, start, end):
    # The linked Blackbaud session has its own hours and admission tiers.
    doc = html(ticket)
    day = date.fromisoformat(start[:10])
    if text(doc, ".Programming_Event_Date") != day.strftime("%A %B %-d"):
        raise ValueError("Cahoon checkout is for a different day")
    opening = clock_time(text(doc, ".Programming_Event_StartTime"))
    closing = clock_time(text(doc, ".Programming_Event_EndTime"))
    if not opening or not closing or not (start[11:16] <= opening < closing <= end[11:16]):
        raise ValueError("Cahoon session is outside the calendar hours")
    rates = {name.get_text(strip=True): value.get_text(strip=True) for name, value in zip(
        doc.select(".Programming_TicketPriceName"), doc.select(".Programming_TicketPriceValue"), strict=True)}
    if not {"Adult": "$12.00", "Senior (60+)": "$10.00", "Student": "$10.00",
            "Adult Member": "$0.00", "Senior Member": "$0.00"}.items() <= rates.items():
        raise ValueError("Cahoon admission rates changed")
    return f"{day}T{opening}", f"{day}T{closing}"


def schema_listing(source, item, page):
    title = plain(item["name"])
    location = item.get("location") or item.get("Location") or {}
    location = location if isinstance(location, list) else [location]
    physical = next((v for v in location if v.get("@type") != "VirtualLocation"), {})
    if (str(item.get("eventAttendanceMode", "")).endswith("OnlineEventAttendanceMode")
            or (location and not physical) or online_only(title, plain(physical.get("name")))):
        return None
    address = physical.get("address") or ""
    if isinstance(address, dict):
        if (source.id == "bartlett-park-district" and address.get("addressLocality") == "Bartlett"
                and not address.get("addressRegion")):
            # The venue's published address in the page header supplies Illinois.
            address = dict(address, addressRegion="IL")
        address = ", ".join(address[key] for key in ("streetAddress", "addressLocality", "addressRegion") if address.get(key))
    geo = physical.get("geo") or {}
    if "concert_hall" == address:
        address = ""
        physical = {}
    name = physical.get("name", "")
    fallback = source.venues.get(words(plain(name)), source.venue)
    venue = place(name, address, fallback, geo.get("latitude"), geo.get("longitude"))
    generic_name = venue.name.casefold() == venue.town.casefold()
    if source.adapter == "eventbrite-organizer" and venue.town.casefold() == source.venue.town.casefold():
        if not venue.street and source.venue.street and street_key(venue.name) == street_key(source.venue.street):
            venue = replace(venue, street=source.venue.street)
        generic_name = generic_name or street_key(venue.name) == street_key(venue.street)
    if (source.venue.street and generic_name
            and venue.state == source.venue.state and street_key(venue.street) == street_key(source.venue.street)):
        venue = replace(venue, name=source.venue.name)
    if source.adapter == "assabet" and name and name.casefold() != source.name.casefold():
        if venue.street and (not source.venue.street or venue.town == source.venue.town):
            location_name = plain(name)
            configured = source.venues.get(words(location_name))
            label = configured.name if configured and venue.key == configured.key else f"{source.name} · {location_name}"
            venue = replace(venue, name=label)
    start, end = item["startDate"], item.get("endDate") or ""
    if source.id == "batavia-park-district":
        # The district labels some published local clocks as UTC, including both December Open Gyms.
        start, end = start.removesuffix("+00:00"), end.removesuffix("+00:00")
    if len(start) == 10 and item.get("doorTime") and source.adapter == "assabet":
        start = f'{start}T{item["doorTime"]}'
        if duration := re.fullmatch(r"PT(\d+)S", item.get("duration", "")):
            end = (datetime.fromisoformat(start) + timedelta(seconds=int(duration[1]))).isoformat()
    offers = item.get("offers") or {}
    offers = offers[0] if isinstance(offers, list) else offers
    status = str(item.get("eventStatus", "")).rsplit("/", 1)[-1]
    status = {"EventCancelled": "cancelled", "EventPostponed": "postponed"}.get(status, "scheduled")
    url = web_link(item.get("url")) or page
    description = plain(item.get("description"))
    if (source.id == "nh-rochester-library" and start.startswith("2026-12-17")
            and url == "https://rochesternh.assabetinteractive.com/calendar/intergenrational-sing-along/"):
        # The monthly excerpt cuts off the address on the library's off-site event page.
        description = text(html(url), ".event-description")
        if "Rochester Senior Center" not in description or "150 Wakefield Street" not in description:
            raise ValueError("Could not confirm the Rochester sing-along location")
        venue = Venue("Rochester Senior Center", "150 Wakefield Street", "Rochester", "NH")
    if (source.id == "fall-river-public-library" and title == "Bookmobile at Mitchell Heights Apartments"
            and "Residents will be given" in description):
        # This visit serves apartment residents off site, despite the library address in WhoFi.
        return None
    if (source.id == "fall-river-public-library" and title == "Writer’s Group Intensive Feedback Sessions"
            and "must attend at least three regular Writer’s Group meetings" in description):
        return None
    if (source.id == "cahoon-index" and urlsplit(url).path ==
            "/events/members-preview-of-the-world-she-made-martha-cahoon-and-the-art-of-reinvention/"):
        # The museum restricts the March preview to members.
        return None
    price = "Free" if item.get("isAccessibleForFree") is True else visible_price(description)
    minimum = offers.get("price", offers.get("lowPrice"))
    maximum = offers.get("highPrice")
    ticket = offers.get("url", "") if offers.get("url") != url else ""
    # Baker's registration forms supply a zero even when no admission price is displayed.
    if source.id == "nh-bow-baker-library" and minimum in (0, "0") and maximum is None:
        minimum = None
    # Palace's calendar lists zero even when admission is handled by a separate box office.
    if minimum in (0, "0") and (offers.get("description") == "Pricing may vary" or source.id == "nh-palace-theatres"):
        minimum = None
    if source.id == "ma-lakeville-library-whofi":
        if not price and minimum is None and maximum is None and any(phrase in description for phrase in (
            "This show is free and open to the public!",
            "This program is sponsored by the Friends of the Lakeville Public Library and is free to the public.",
            "This program is sponsored by the Friends of the Lakeville Library; it is free and open to all.",
            "Join us at the Library for a free movie matinee",
        )):
            price = "Free"
        # Indoor crafts have no confirmed finish. The listed finish is after the library closes.
        if (title == "Snowperson Jubilee Crafts" and start == "2026-12-12T17:00+00:00"
                and end == "2026-12-12T20:00+00:00" and "Library closes at 2pm" in description):
            end = ""
            if "free family holiday crafts" in description:
                price = "Free"
    if source.id == "cahoon-index":
        # The calendar embeds its dated checkout in a WordPress button shortcode.
        booking = re.search(r'https://71251\.blackbaudhosting\.com/71251/tickets\?tab=2&txobjid=[\da-f-]{36}', description)
        checkout = booking[0] if booking else ""
        if (not checkout and start.startswith("2027-04-22T") and url ==
              "https://cahoonmuseum.org/events/folk-art-fun-folk-art-around-the-country-thursday/"):
            # Blackbaud lists Thursday in the April Vacation Week date picker only.
            checkout = "https://71251.blackbaudhosting.com/71251/tickets?tab=2&txobjid=0818a59b-dc22-43f1-bf89-c76838d79508"
        ticket = checkout or ticket
        description = re.sub(r"\[fusion_button\b.*?\[/fusion_button\]", "", description).strip()
        # The museum publishes zero even for programs that require admission.
        if minimum in (0, "0"):
            minimum = None
        if minimum is None and "included with admission" in description.lower():
            price = "Included with admission"
            if checkout:
                start, end = cahoon_admission(ticket, start, end)
                price = "Adults $12, seniors and students $10, members free"
        elif rate := re.search(r"\$\d+ for non-members\b", description, re.I):
            price = rate[0]
    if (source.id == "hog-island-beer-orleans" and start.startswith("2026-12-17")
            and url == "https://hogislandbeerco.com/events/g-love-holiday-show/"):
        # The fundraiser directs attendees to separate registration without a public price.
        price, minimum, maximum = "", None, None
        ticket = "https://www.friendsofnausetbeach.org/new-page-5"
    types = item.get("@type") or []
    types = {kind.rsplit("/", 1)[-1] for kind in ([types] if isinstance(types, str) else types)}
    listing_source = replace(source, category="Theater") if "TheaterEvent" in types else source
    listing = record(listing_source, url, url, title, start, end=end, venue=venue, description=description,
                  minimum=minimum, maximum=maximum, price=price, ticket=ticket, status=status,
                  category="Arts & culture" if "ScreeningEvent" in types else None)
    # This one-minute slot represents a drop-in game available during library hours.
    if (source.id == "fall-river-public-library" and words(title) == "rudolph s reindeer game"
            and listing.start_time == "08:00" and listing.end_time == "08:01"):
        return None
    return listing


LIBRARY_ADMIN = re.compile(
    r"\b(?:library closed|delayed opening|early closing|room reservation|trustees? meeting|home project|"
    r"library (?:committee|board) meeting|staff (?:appreciation|meeting|training))\b"
    r"|^\s*(?:library open|room booked|community booking)\s*$",
    re.I,
)


def cahoon_more(doc):
    # Modern Events Calendar uses its Load More form, not the empty WordPress archive pages.
    if not doc.select_one(".mec-load-more-button"):
        return
    script = next((node.get_text() for node in doc.select("script") if ".mecListView(" in node.get_text()), "")
    if not script:
        raise ValueError("Missing Cahoon calendar pagination settings")
    settings = dict(re.findall(r'(\w+): "([^"]*)"', script.split(".mecListView(", 1)[1]))
    url = "https://cahoonmuseum.org/wp-admin/admin-ajax.php"
    attributes = settings["atts"]
    if not all(field.startswith("atts%5B") for field in attributes.split("&")):
        raise ValueError("Unexpected Cahoon calendar options")
    for _ in range(3):
        query = urlencode({"action": "mec_list_load_more", "mec_start_date": settings["end_date"],
                           "mec_offset": settings["offset"], "current_month_divider": settings["current_month_divider"],
                           "apply_sf_date": 0})
        body, redirect = http.read_page(url, 15, 8 * 1024 * 1024, data=f"{query}&{attributes}".encode(), ajax=True)
        if redirect:
            raise ValueError("Cahoon calendar redirected its pagination request")
        settings = json.loads(body)
        if not settings["count"]:
            return
        events = list(schema_events(BeautifulSoup(settings["html"], "html.parser")))
        if len(events) != settings["count"]:
            raise ValueError("Incomplete Cahoon calendar page")
        yield from events
        if not settings["has_more_event"]:
            return


def tribe_list(source, today):
    page = source.feed or source.url
    host = urlsplit(page).netloc
    entries = {}
    for _ in range(4):
        try:
            doc = html(page)
        except (OSError, HTTPException):
            if not entries:
                raise
            # The earlier pages still establish a coverage window for this refresh.
            break
        events = list(schema_events(doc))
        if source.id == "cahoon-index":
            events.extend(cahoon_more(doc))
        if not events and not doc.select_one(".tribe-events-c-messages__message"):
            raise ValueError("Event calendar is missing its structured schedule")
        for event in events:
            if listing := schema_listing(source, event, page):
                key = f"{listing.url}#{listing.start_date}T{listing.start_time}"
                entries[key] = replace(listing, key=key)
        page = link(doc, "a.tribe-events-c-nav__next[href]", page)
        if not page:
            break
        if urlsplit(page).netloc != host:
            raise ValueError("Calendar pagination left the publisher's site")
    return dated_snapshot(entries.values(), today)


def kane_forest(source, today):
    doc = html(source.url)
    calendar = doc.select_one(".events-container .events-row")
    if not calendar:
        raise ValueError("Forest preserve page is missing its upcoming events")
    programs = {}
    for event in calendar.select("article a.content-wrapper[href]"):
        details = event.select(".event-details span")
        if len(details) != 2:
            raise ValueError("Forest preserve event is missing its time or location")
        time_label, venue_name = (span.get_text(" ", strip=True) for span in details)
        venue = source.venues.get(words(venue_name))
        if not venue:
            continue
        day = datetime.strptime(text(event, ".event-date"), "%b %d, %Y").date()
        url = web_link(urljoin(source.url, event["href"]))
        start, end = workshop_times(day, time_label)
        if not start:
            raise ValueError("Forest preserve event has no published start time")
        if url:
            programs[url] = (text(event, ".event-name"), start, end, venue)

    entries = []
    pages = read_details(source.url, programs, html) if programs else ()
    for url, detail in pages:
        title, start, end, venue = programs[url]
        # The first two paragraphs repeat the listing's time and location.
        paragraphs = detail.select(".event-details > .container > p")[2:]
        description = " ".join(p.get_text(" ", strip=True) for p in paragraphs if not p.select_one(".btn"))
        entries.append(record(source, url, url, title, start, end=end, venue=venue, description=description))
    return dated_snapshot(entries, today)


def assabet(source, today):
    entries = {}
    for offset in range(3):
        year, month0 = divmod(today.year * 12 + today.month - 1 + offset, 12)
        month = month0 + 1
        through = date(year, month, calendar.monthrange(year, month)[1])
        page = urljoin(source.feed or source.url, f"{year}-{calendar.month_name[month].lower()}/")
        doc = html(page)
        if not doc.select_one(f".calendar-month-name.month-{year}-{month:02d}"):
            raise ValueError("Library returned a different month than requested")
        structured = list(schema_events(doc))
        if not structured and doc.select_one(".listing-event.event h3 a[href]"):
            raise ValueError("Library calendar is missing structured event data")
        for item in structured:
            if LIBRARY_ADMIN.search(plain(item.get("name"))):
                continue
            if listing := schema_listing(source, item, page):
                entries[listing.key] = listing
        for card in doc.select(".listing-event.event"):
            title = text(card, "h3 a[href]")
            state, _ = status_title(title)
            if state == "scheduled" or LIBRARY_ADMIN.search(title) or online_only(title, text(card, ".event-location")):
                continue
            url = link(card, "h3 a[href]", page)
            if url in entries:
                entries[url] = replace(entries[url], status=state, title=status_title(title)[1])
                continue
            day = re.search(r"[A-Za-z]+\s+(\d{1,2})\b", text(card, ".event-day"))
            if day:
                date_label = date(year, month, int(day[1]))
                time_label = text(card, ".event-time").split("—", 1)[0]
                venue = place(source.venue.name, text(card, ".event-location-address"), source.venue)
                entries[url] = record(source, url, url, title, at(date_label, time_label), venue=venue,
                                      description=text(card, ".event-description-excerpt"), status=state)
    return Snapshot(tuple(entries.values()), through)


def bibliocommons(source, today):
    rss = ET.fromstring(get(source.feed))
    channel = rss.find("channel")
    if channel is None or not channel.findtext("title"):
        raise ValueError("BiblioCommons calendar feed is missing its RSS channel")
    ns = {"bc": "http://bibliocommons.com/rss/1.0/modules/event/"}
    entries = []
    for item in channel.findall("item"):
        title = plain(item.findtext("title"))
        location = item.find("bc:location", ns)
        if location is None or item.findtext("bc:is_virtual", namespaces=ns) == "true" or LIBRARY_ADMIN.search(title):
            continue
        fields = {part.tag.rsplit("}", 1)[-1]: plain(part.text) for part in location}
        street = " ".join(fields[key] for key in ("number", "street") if fields.get(key))
        if not street or not fields.get("name") or not fields.get("state"):
            continue
        name = f"{source.name} · {fields['name']}"
        venue = Venue(name, street, fields.get("city", source.venue.town), fields["state"],
                      float(fields["latitude"]) if fields.get("latitude") else None,
                      float(fields["longitude"]) if fields.get("longitude") else None)
        url = web_link(item.findtext("link"))
        if not url or not title:
            raise ValueError("BiblioCommons event is missing its title or detail URL")
        start = item.findtext("bc:start_date_local", namespaces=ns)
        end = item.findtext("bc:end_date_local", namespaces=ns)
        status = "cancelled" if item.findtext("bc:is_cancelled", namespaces=ns) == "true" else "scheduled"
        description = plain(item.findtext("description"))
        topics = " ".join(plain(tag.text) for tag in item.findall("category"))
        entries.append(record(source, url, url, title, start, end=end, venue=venue, description=description,
                              hints=topics, price=visible_price(description), status=status))
    return dated_snapshot(entries, today)


def ical_venue(source, title, address):
    if online_only(title, address):
        return None
    if source.adapter in ("civicplus", "mapped-ical"):
        # A single town category can span buildings, offsite events and remote meetings.
        return source.venues.get(words(plain(address)))
    location = words(address)
    venue = source.venues.get(location)
    if source.adapter == "trumba" or source.id == "kane-county-cougars":
        return venue
    if source.adapter not in ("libcal", "communico"):
        return venue or place("", address, source.venue)
    if LIBRARY_ADMIN.search(title):
        return None
    if source.adapter == "communico":
        building, _, room = address.partition(" - ")
        venue = source.venues.get(words(building))
        if words(building) == words(source.venue.name):
            if not plain(room) and (offsite := source.venues.get(words(title))):
                return offsite
            venue = source.venue
        return replace(venue, name=f"{venue.name} · {plain(room)}") if venue and plain(room) else venue
    if source.venues:
        return venue or source.venues.get(words(address.rsplit(",", 1)[-1]))
    if not location or re.search(r"\b(?:online|off ?site|community site|non library)\b|^other$", location):
        return None
    venue = place("", address, source.venue)
    return venue if venue.street else replace(source.venue, name=f"{source.venue.name} · {plain(address)}")


def ical_ticket(description, prefix):
    if not prefix:
        return ""
    tickets = set()
    for ticket_url in re.findall(r"https?://[^\s<>'\"()\[\]]+", plain(description)):
        ticket_url = ticket_url.rstrip(".,;")
        if not ticket_url.startswith(prefix):
            continue
        parsed = urlsplit(ticket_url)
        if parsed.hostname == "fareharbor.com":
            # Some listings reuse a ticket_url to an old month in the item's calendar.
            path = re.sub(r"(/items/\d+/)calendar/\d{4}/\d{1,2}/$", r"\1", parsed.path)
            ticket_url = parsed._replace(path=path).geturl()
        tickets.add(ticket_url)
    return tickets.pop() if len(tickets) == 1 else ""


def thayer_details(item, title, address, description, venue, price):
    # Room holds also appear under public program categories with no description.
    categories = item.get("CATEGORIES")
    category = categories.to_ical() if categories else b""
    if category in (b"Staff Programs", b"Holiday: Closed"):
        return None, price
    # Outside groups also book rooms without advertising a public program.
    if category == b"Non-Library" and (
            description in ("", title, "Committee Meeting", "Workshop for Retirement - Apollon Wealth")
            or "must be pre-registered OLLI Members" in description):
        return None, price
    if not description and re.search(
            r"(?:^| - )Hold (?:Terri\b|Date\b|possible program\b|for )", title, re.I):
        return None, price
    if title == "Murder Mystery Meeting" and description.startswith("For members of the Teen Advisory Group"):
        return None, price
    if title == "Possible Genealogy Club" or title.startswith("Possible presentation - "):
        return None, price
    if (address == "Other" and plain(title) == "Monday at the Mall - Storytime for Children"
            and "Storytime is located at South Shore Plaza, in the Play area of the Food Court" in description):
        venue = Venue("South Shore Plaza · Food Court Play Area", "250 Granite Street", "Braintree")
    if re.search(r"\b(?:program is free(?=[.!]|$| and )|free and open to all|free tickets given out)\b",
                 description, re.I):
        price = "Free"
    return venue, price


def ical(source, today):
    return parse_ical(source, today, get(source.feed or source.url))


def parse_ical(source, today, data):
    """Expand iCalendar bytes offline using the source's venue and date window."""
    feed = source.feed or source.url
    event_calendar = Calendar.from_ical(data)
    # Localist publishes this display name instead of an IANA zone.
    if event_calendar.get("X-WR-TIMEZONE") == "Eastern Time (US & Canada)":
        event_calendar["X-WR-TIMEZONE"] = EASTERN.key
    civic = urlsplit(feed).path.lower().endswith("/common/modules/icalendar/icalendar.aspx")
    through = today + timedelta(days=source.horizon_days)
    entries = []
    withdrawn = []
    trumba = source.adapter == "trumba"
    for item in recurring_ical_events.of(event_calendar, keep_recurrence_attributes=True).between(today - timedelta(days=1), through + timedelta(days=1)):
        title, address = str(item.get("SUMMARY", "")), str(item.get("LOCATION", ""))
        descriptor = str(item.get("DESCRIPTION", ""))
        # The Rhumb Line fills in individual dates on an untitled Sunday series.
        if source.id == "rhumb-line" and not title.strip():
            continue
        venue = ical_venue(source, title, address)
        price = visible_price(descriptor)
        if source.id == "thayer-public-library":
            venue, price = thayer_details(item, title, address, plain(descriptor), venue, price)
        if venue is None:
            continue
        start = item.decoded("DTSTART")
        end = item.decoded("DTEND", None)
        if source.id == "kane-county-cougars":
            # The team schedules first pitch. Google Calendar fills in nominal finish times.
            title = f"{source.name} {'· ' if not title.startswith('v.') else ''}{title}"
            end = None
        # CivicPlus gives some one-day notices the same start and end date.
        # Other all-day events have an exclusive end date.
        if end and not isinstance(end, datetime) and not (civic and end == start):
            end -= timedelta(days=1)
        event_link = item.get("URL") or (item.get("X-TRUMBA-LINK") if trumba else "")
        url = web_link(str(event_link or "")) or source.url
        uid = str(item["UID"])
        if source.adapter == "civicplus":
            if not isinstance(start, datetime):
                continue
            # The URL field points back to the subscription, while DESCRIPTION
            # ends with the individual notice. Require its ID and publisher.
            notice = re.search(r"https?://[^/\s]+/calendar\.aspx\?EID=(\d+)\s*$", descriptor, re.I)
            if not notice or notice[1] != uid or urlsplit(notice[0].strip()).hostname != urlsplit(source.url).hostname:
                raise ValueError(f"Missing or conflicting CivicPlus notice for {uid}")
            url, descriptor = notice[0].strip(), descriptor[:notice.start()]
            if isinstance(end, datetime) and end.date() == start.date() and end.time() == time(23, 59):
                end = None
        if source.adapter == "communico" and uid.isdecimal():
            url = urljoin(source.url, f"/event/{uid}")
        status = "cancelled" if str(item.get("STATUS", "")).upper() == "CANCELLED" else "scheduled"
        if source.adapter == "civicplus" and (cancel := re.fullmatch(r"(.+?)\s+cancell?ed", title, re.I)):
            title, status = cancel[1], "cancelled"
        if trumba and source.ticket_prefix:
            tickets = {web_link(a["href"]) for a in BeautifulSoup(descriptor, "html.parser").select("a[href]")
                       if a["href"].startswith(source.ticket_prefix)}
            ticket = tickets.pop() if len(tickets) == 1 else ""
        else:
            ticket = ical_ticket(descriptor, source.ticket_prefix)
        if source.id == "create-escape-diy":
            # The widget assigns new random UIDs on every request.
            uid = f"{words(title)}:{venue.key}"
        key = f"{uid}:{item.decoded('RECURRENCE-ID', start)}"
        listing = record(source, key, url, title, start, end=end, venue=venue,
                         description=descriptor, price=price, status=status, ticket=ticket)
        if (source.id == "nh-milford-community" and title == "Rise Up Singing"
                and venue.name == "UUCM · Emerson Hall" and "We meet in the Fireside Room" in listing.description):
            listing = replace(listing, venue=replace(venue, name="UUCM · Fireside Room"))
        # The libraries' public program calendars correct the recurring Google Calendar slots.
        if (source.id == "nh-farmington-library" and title == "Lego Saturdays!"
                and date.fromisoformat(listing.start_date).weekday() == 5
                and (listing.start_time, listing.end_time) == ("10:30", "13:30")):
            listing = replace(listing, start_time="10:00")
        if (source.id == "nh-newington-library" and title == "Story Time"
                and date.fromisoformat(listing.start_date).weekday() == 4
                and (listing.start_time, listing.end_time) == ("11:00", "12:00")
                and listing.description.startswith("For Preschool children and their caregivers.")):
            listing = replace(listing, end_time="11:30", description=listing.description.replace(
                "For Preschool children", "For children from birth through pre-K", 1))
        if (source.id == "thayer-public-library" and listing.start_time == "10:00" and listing.end_time == "16:00"
                and listing.start_date < listing.end_date and "drop-in" in descriptor
                and "Come by anytime between 10:00 a.m. and 4:00 p.m." in descriptor):
            # Each LibCal range covers consecutive craft days, with a break between ranges.
            day = max(today - timedelta(days=1), date.fromisoformat(listing.start_date))
            last = min(through, date.fromisoformat(listing.end_date))
            while day <= last:
                entries.append(replace(listing, key=f"{key}:{day}", start_date=str(day), end_date=str(day)))
                day += timedelta(days=1)
        else:
            entries.append(listing)
    if source.adapter in ("libcal", "communico", "trumba"):
        return dated_snapshot(entries, today)
    return Snapshot(tuple(entries), through, withdrawn_keys=tuple(withdrawn))


def meetup(source, today):
    snapshot = ical(source, today)
    entries = []
    group = urlsplit(source.url)
    by_url = defaultdict(list)
    # A closure can suppress other events even when its title isn't selected.
    accepts = None if source.closures else source_listing_filter(source)
    for item in snapshot.listings:
        if accepts and not accepts(item.title, item.url, item.start_date):
            continue
        if source.id == "ma-westfield-ma-card-and-board-game-club-westcomm":
            day = date.fromisoformat(item.start_date)
            if "1st & 3rd Wednesday" not in item.title or day.weekday() != 2 or (day.day - 1) // 7 not in (0, 2):
                continue
        by_url[item.url].append(item)
    for url, listings in by_url.items():
        parts = urlsplit(url)
        # Meetup uses numeric event IDs and 13-letter recurring occurrence IDs.
        event_path = re.escape(group.path.rstrip("/")) + r"/(?:\d+|[a-z]{13})/?"
        if parts.scheme != group.scheme or parts.netloc != group.netloc or not re.fullmatch(event_path, parts.path):
            raise ValueError("Meetup returned an invalid event link")
        details = list(schema_events(html(url)))
        for listing in listings:
            start = (listing.start_date, listing.start_time)
            events = [event for event in details if local_parts(event["startDate"]) == start]
            if not events:
                raise ValueError(f"Meetup page and calendar disagree on the event start: {url}")
            listings_at_start = [detail for event in events if (detail := schema_listing(source, event, url))]
            if not listings_at_start:
                continue
            detail = next((item for item in listings_at_start if item.venue.street and item.venue.town), listings_at_start[0])
            venue = detail.venue if detail.venue.street and detail.venue.town else listing.venue
            if not venue.street or not venue.town:
                raise ValueError(f"Meetup event is missing a venue address: {url}")
            gaming_fee = re.search(r"\$\d+(?:\.\d{2})? gaming fee\b", listing.description, re.I)
            kind, price, low, high = price_fields(gaming_fee[0] if gaming_fee else detail.price_text or listing.price_text)
            status = listing.status if listing.status != "scheduled" else detail.status
            entries.append(replace(listing, venue=venue, ticket_url=listing.ticket_url or url, status=status,
                                   price_kind=kind, price_text=price, price_min=low, price_max=high))
    return replace(snapshot, listings=tuple(entries))


def ical_series(source, today):
    snapshot = ical(source, today)
    by_day = defaultdict(list)
    entries = []
    for entry in snapshot.listings:
        if entry.start_time:
            by_day[entry.start_date].append(entry)
        else:
            entries.append(entry)
    for day, sessions in by_day.items():
        first = min(sessions, key=lambda entry: entry.start_time)
        description = " ".join(f"{entry.title}. {entry.description}".strip() for entry in sessions)
        entries.append(replace(first, key=day, title=f"{source.name} Lessons & Social", description=description,
                               end_date="", end_time="", status="cancelled" if all(
                                   entry.status == "cancelled" for entry in sessions) else "scheduled"))
    return replace(snapshot, listings=tuple(entries))


def wild_apricot(source, today):
    page = html(source.url)
    upcoming = page.select_one(".upcomingEventsContainer")
    if not upcoming:
        raise ValueError("WildApricot calendar is missing its upcoming events section")
    urls = {urljoin(source.url, item["href"]) for item in upcoming.select("a.eventDetailsLink[href]")}
    entries = []
    for url in sorted(urls):
        if urlsplit(url).hostname != urlsplit(source.url).hostname or not re.fullmatch(r"/event-\d+", urlsplit(url).path):
            continue
        for entry in ical(replace(source, url=url, feed=f"{url}/export"), today).listings:
            if entry.start_time == entry.end_time == "00:00" and entry.start_date < entry.end_date:
                last_day = date.fromisoformat(entry.end_date) - timedelta(days=1)
                entry = replace(entry, start_time="", end_time="", end_date=last_day.isoformat())
            entries.append(entry)
    return dated_snapshot(entries, today)


def detail_pages(source, selector, *, attribute="href", index_doc=None):
    index = source.feed or source.url
    doc = html(index) if index_doc is None else index_doc
    if selector:
        links = [item[attribute] for item in doc.select(selector)]
        if source.id == "batavia-library" and (next_page := link(doc, '.pager__item--next a[href]', index)):
            # The second page contains later in-person events omitted by the first page.
            current, target = urlsplit(index), urlsplit(next_page)
            if (target.netloc, target.path) != (current.netloc, current.path):
                raise ValueError("Batavia library pagination left its upcoming calendar")
            links.extend(item[attribute] for item in html(next_page).select(selector))
        if not links and source.adapter == "wix-events":
            links = wix_calendar_links(source, doc)
        if not links and source.id == "nh-bow-baker-library" and doc.select_one(DETAIL_SELECTORS["library-calendar"][0]):
            # The two selected events can age out while the upcoming calendar remains healthy.
            return []
    else:
        links = (item["url"] for group in structured_data(doc)
                 if isinstance(group, dict) and group.get("@type") == "ItemList"
                 for item in group.get("itemListElement", [])
                 if isinstance(item, dict) and isinstance(item.get("url"), str) and item["url"])
    return read_details(source.url, links, html)


def taffeta(source, today):
    entries = []
    for url, doc in detail_pages(source, '.uui-layout88_item a[href^="/shows/"]'):
        title = text(doc, "h1")
        parts = doc.select(".uui-event_time-wrapper")
        if not parts:
            raise ValueError("Taffeta detail has no schedule")
        day = date_on_page(parts[0].get_text(" ", strip=True), today)
        time_label = parts[1].get_text(" ", strip=True) if len(parts) > 1 else ""
        door_label, _, show_label = time_label.partition("Show:")
        description = text(doc, ".confirm-description, .w-richtext")
        ticket = doc.select_one('iframe[src*="opendate.io/confirms/"]')
        age = re.search(r"\b(?:1[68]\+|21\+|All ages)\b(?:\s*\([^)]*\))?", doc.h1.parent.get_text(" ", strip=True), re.I)
        if age is None:
            age = re.search(r"(?:\b1[68]\+|\b21\+|\bAll ages)(?:\s*\([^)]*\))?", doc.h1.parent.parent.get_text(" ", strip=True), re.I)
        entries.append(record(source, url, url, title, at(day, show_label), description=description,
                              ticket=ticket["src"] if ticket else "", doors=clock_time(door_label),
                              price=visible_price(description), age=age[0] if age else ""))
    return Snapshot(tuple(entries))


def the_cut(source, today):
    entries = []
    clock = r"\d{1,2}(?::\d{2})?\s*[AP]\.?M\.?"
    schedule = re.compile(rf"([A-Za-z]+), ([A-Za-z]+ \d{{1,2}}, 20\d{{2}}) at ({clock})", re.I)
    rate = r"\$\s*(\d+(?:\.\d{2})?)"
    prices = re.compile(rf"\b(GA Standing|GA Seated|Reserved Seating|Price at the Door):\s*"
                        rf"{rate}(?:\s*[-–]\s*{rate})?", re.I)
    selector = 'a[href^="/pages/events/"], a[href^="https://thecutlive.com/pages/events/"]'
    for url, doc in detail_pages(source, selector):
        title = plain(text(doc, "title")).removesuffix(" – The Cut")
        page = doc.select_one("main") or doc
        body = plain(page.get_text(" ", strip=True))
        # The responsive layouts repeat the date field beside the icon. Descriptions can mention other shows.
        starts = set()
        for icon in page.select('img[alt="Event Date and Time Icon" i]'):
            for field in icon.parents:
                if field is page:
                    break
                if match := schedule.fullmatch(plain(field.get_text(" ", strip=True))):
                    weekday, label, show = match.groups()
                    day = date_on_page(label, today)
                    if weekday.casefold() not in (day.strftime("%A").casefold(), day.strftime("%a").casefold()):
                        raise ValueError(f"The Cut event detail has a conflicting weekday ({url})")
                    starts.add(at(day, show))
                    break
        if not title or not starts:
            raise ValueError(f"The Cut event detail is missing a title or showtime ({url})")
        doors = {clock_time(value) for value in re.findall(rf"\bDoors:\s*({clock})\b", body, re.I)}
        tiers = prices.findall(body)
        # A door charge on a ticketed show can be separate from admission.
        admission = [(low, high) for label, low, high in tiers if label.casefold() != "price at the door"]
        amounts = [amount for tier in admission or [tier[1:] for tier in tiers] for amount in tier if amount]
        age = re.search(r"\b(all ages\b|16\+|18\+|21\+)(?:\s+(?:event|show))?"
                        r"(?:\s*[-–—]\s*(under 18 must be accompanied by an adult))?", body, re.I)
        meta = doc.select_one('meta[property="og:description"], meta[name="description"]')
        # Shared pages can have a different booking link for each start.
        tickets = {anchor["href"] for anchor in page.select('a[href^="https://app.opendate.io/e/"]')}
        ticket = next(iter(tickets)) if len(starts) == len(tickets) == 1 else ""
        price = ""
        if not amounts and not tickets:
            if cover := re.search(rf"{rate}\s+cover(?: charge)? at the door\b", body, re.I):
                price = f"${cover[1]} at the door"
        category = "Arts & culture" if re.search(r"\b(?:burlesque|magic show)\b", title, re.I) else None
        for start in sorted(starts):
            entries.append(record(source, f"{url}#{start}", url, title, start, category=category,
                                  description=meta.get("content", "") if meta else "", ticket=ticket,
                                  doors=next(iter(doors)) if len(doors) == 1 else "", price=price,
                                  age=" – ".join(part for part in age.groups() if part) if age else "",
                                  minimum=min(amounts, key=float, default=None),
                                  maximum=max(amounts, key=float, default=None)))
    return dated_snapshot(entries, today)


def rhp(source, today):
    entries = []
    selector = ('a.url[href*="/event/"], a[href*="/event/"]:has(.rhp-event__title--list), '
                'a.url[href*="/category/series/"]')
    for url, doc in detail_pages(source, selector):
        title, date_label = text(doc, "h1"), text(doc, ".eventStDate")
        if (source.id == "spire-center-for-performing-arts"
                and urlsplit(url).path == "/event/weekend-with-the-swinging-steaks-package/"):
            # One ticket for the two separately listed performances.
            continue
        if re.search(r"\b(?:gift cards?|season package)\b", title, re.I):
            continue
        description = text(doc, ".singleEventDescription")
        meta = doc.select_one('meta[property="og:description"]')
        price = visible_price(description) or visible_price(meta.get("content", "") if meta else "")
        if source.id == "spire-center-for-performing-arts":
            price = text(doc, ".eventCost") or price
        genre = " ".join(a.get_text(" ", strip=True) for a in doc.select('a[href*="/genre/"]'))
        hints = f"{genre} {description[:1500]}"
        series = doc.select(".rhp-event-series-individual")
        if "/category/series/" in url and not series:
            raise ValueError("Performance series has no individual showtimes")
        for slot in series or [doc]:
            shown_date = text(slot, ".rhp-event-series-date") if series else date_label
            day = date_on_page(shown_date, today)
            times = text(slot, ".rhp-event-series-time") if series else text(slot, ".eventDoorStartDate")
            labels = re.split(r"\bShow\s*[:|]", times, maxsplit=1)
            show = labels[-1]
            doors = clock_time(labels[0]) if "Door" in labels[0] else ""
            ticket = link(slot, 'a[href*="/ticket/p/"]', url)
            if source.id == "spire-center-for-performing-arts" and not ticket and not series:
                rsvp = slot.select_one('a[href="https://charity.pledgeit.org/NoMedicallyNecessaryPlymouth"]')
                if rsvp and rsvp.get_text(strip=True) == "Free Show":
                    ticket, price = rsvp["href"], "Free"
            state, _ = status_title(text(slot, ".rhp-event-series-dates-cta"))
            start = at(day, show)
            key = f"{url}#{start}" if series else url
            entries.append(record(source, key, url, title, start, description=description, ticket=ticket,
                                  price=price, hints=hints, doors=doors, status=state))
    return Snapshot(tuple(entries))


SQUARESPACE_HOURS = re.compile(r"^(?:closed(?:$| for\b)|closing early\b|special hours\b)", re.I)

CASTLE_OPEN_MIC = "https://www.eventbrite.com/e/brew-n-laughs-tickets-1987698324195"
CASTLE_HOLIDAY_BOOKING = "https://www.eventbrite.com/e/brew-n-laughs-comedy-holiday-party-tickets-2006147939491"
CASTLE_BOOKING_MISMATCH = "mismatch"
# Dated terms from the individual registrations linked by the brewery.
CASTLE_ADMISSION = {
    ("2026-12-12", "/calendar/pottery-and-beer-tasting"):
        ("www.potterywithapurpose.com", "/products/pottery-workshops-castle-island-brewing-south-boston-boston-ma",
         "$80", "12:55", "Minors need a ticket and a ticketed parent or guardian"),
    ("2026-12-15", "/calendar/paint-sip-the-winter-lantern"):
        ("www.eventbrite.com", "/e/the-winter-lantern-paint-sip-norwood-tickets-2004745466657", "$30 + tax", "17:45", "21+"),
    ("2026-12-29", "/calendar/skip-the-small-talk-1"):
        ("www.skipthesmalltalk.com", "/store/skip-the-small-talk-night-at-castle-island-brewing-south-boston-tuesday-december-29-2026",
         "$15 sale ($30 regular)", "18:45", "21+"),
}


def clover_hudson_occurrences(event, today):
    weekly = {"walking club tuesdays": 1, "dj trivia wednesdays": 2, "musical bingo fridays": 4}
    weekday = weekly.get(words(event.title))
    first, last = date.fromisoformat(event.start_date), date.fromisoformat(event.last_day)
    if weekday is None or first.weekday() != weekday or last.weekday() != weekday or (last - first).days < 7:
        return [event]
    start_time = event.start_time
    if weekday == 2:
        # The brewery lists team sign-ups separately from the start of trivia.
        if announced := re.search(r"\bgame starting at\s+([^!.,]+)", event.description, re.I):
            start_time = clock_time(announced[1]) or start_time
    day = max(first, today)
    day += timedelta(days=(weekday - day.weekday()) % 7)
    sessions = []
    while day <= last:
        local_date = day.isoformat()
        sessions.append(replace(event, key=f"{event.key}#{local_date}", start_date=local_date,
                                end_date=local_date, start_time=start_time))
        day += timedelta(weeks=1)
    return sessions


def published_sessions(event, label, *, bingo=False):
    # The calendar block starts at doors or spans multiple services.
    clock = r"(\d{1,2}(?::\d{2})?\s*[AP]M)"
    pattern = (rf"Doors open early at {clock}.*?matinee game starts at {clock}" if bingo
               else rf"Service Times:\s*{clock}\s*&\s*{clock}(?!\s*[,&])")
    match = re.search(pattern, label, re.I)
    if not match:
        raise ValueError("Missing published program times")
    first, second = map(clock_time, match.groups())
    if not (event.start_time == first < second < event.end_time and event.start_date == event.end_date):
        raise ValueError("Program times disagree with calendar block")
    if bingo:
        return [replace(event, doors=first, start_time=second)]
    return [replace(event, key=f"{event.key}#{hour}", title="Christmas Eve Service",
                    start_time=hour, end_time="", end_date="") for hour in (first, second)]


def squarespace_events(source, today):
    if source.feed:
        return squarespace_event_collection(source, today)
    doc = html(source.url)
    if not doc.select_one(".eventlist"):
        if doc.select_one("body.collection-type-events"):
            return squarespace_event_collection(source, today)
        raise ValueError("Squarespace events page is missing its calendar")
    entries = []
    through = today
    for card in doc.select(".eventlist article.eventlist-event"):
        title = re.sub(r"(?:\s+\(Copy\))+$", "", text(card, ".eventlist-title"))
        export = card.select_one("a.eventlist-meta-export-google[href]")
        if not export:
            return squarespace_event_collection(source, today)
        # The calendar link includes full start and end dates, even for overnight events.
        query = parse_qs(urlsplit(export["href"]).query)
        start, end = query["dates"][0].split("/")
        if len(start) == 8:
            start = date.fromisoformat(start)
            end = date.fromisoformat(end) - timedelta(days=1)
        else:
            start, end = datetime.fromisoformat(start), datetime.fromisoformat(end)
        address = query.get("location", [""])[0]
        address_label = text(card, ".eventlist-meta-address")
        venue = source.venues.get(words(re.sub(r"\s*\(map\)$", "", address_label, flags=re.I)))
        resolved = venue or place("", address, source.venue)
        zone = venue_timezone(resolved.state)
        through = max(through, date.fromisoformat(local_parts(start, zone)[0]))
        if local_parts(end, zone)[0] < today.isoformat() or online_only(title, address) or SQUARESPACE_HOURS.match(title):
            continue
        if source.venues and venue is None:
            continue
        url = link(card, ".eventlist-title a[href]", source.url)
        description = text(card, ".eventlist-description")
        ticket = doors = ""
        if source.id == "nh-aerial-moon" and title in source.include_titles:
            detail = html(url)
            description = text(detail, ".eventitem-column-content") or description
            ticket = link(detail, '.eventitem-column-content a[href^="https://groovio.com.au/share/"]', url)
        if source.id == "clover-road-hudson" and words(title) == "dj trivia wednesdays":
            description = text(html(url), ".eventitem-column-content") or description
        if source.id == "portico-brewing" and words(title) == "wicked queer stand up comedy":
            detail = html(url)
            schedule = text(detail, ".eventitem-column-content")
            clocks = r"\d{1,2}:\d{2}\s*[-–]\s*\d{1,2}:\d{2}\s*[ap]m"
            if show := re.search(rf"\bComedy Show\s*:\s*({clocks})\b", schedule, re.I):
                local_date = date.fromisoformat(local_parts(start, zone)[0])
                start, end = workshop_times(local_date, show[1])
                if door_label := re.search(r"\bDoors\s*:\s*(.+?)\bComedy Show", schedule, re.I):
                    doors = clock_time(door_label[1])
                booking = link(detail, '.eventitem-column-content a[href*="eventbrite.com/e/"]', url)
                if booking_id := eventbrite_booking_id(booking):
                    ticket = f"https://www.eventbrite.com/e/{booking_id}"
        event = record(source, url, url, title, start, end=end, description=description,
                       venue=resolved, price=visible_price(description), ticket=ticket, doors=doors)
        if source.id == "ma-kofcwhitmancom-map" and event.title == "Monday Night Bingo":
            entries.extend(published_sessions(event, description or text(card, ".eventlist-excerpt"), bingo=True))
        elif source.id == "ma-quaboagchurchorg-map" and event.title == "Christmas Eve":
            entries.extend(published_sessions(event, description))
        elif source.id == "clover-road-hudson":
            sessions = clover_hudson_occurrences(event, today)
            entries.extend(sessions)
            if sessions:
                through = max(through, date.fromisoformat(sessions[-1].start_date))
        else:
            entries.append(event)
    return Snapshot(tuple(entries), through)


def squarespace_event_collection(source, today):
    separator = "&" if urlsplit(source.url).query else "?"
    feed = get_json(source.feed or f"{source.url}{separator}format=json")
    if feed.get("collection", {}).get("type") != 1 and feed.get("collection", {}).get("typeName") != "events":
        raise ValueError("Squarespace response is missing an events collection")
    rows = feed.get("upcoming", feed.get("items")) if source.feed else feed.get("items")
    if not isinstance(rows, list):
        raise ValueError("Squarespace calendar collection data is missing")
    castle = source.id == "castle-island-brewing"
    closures = tuple(castle_closures(rows, source.venues)) if castle else ()
    holiday_url = source.url + "/dont-drown-comedy-show-4"
    holiday_path = urlsplit(holiday_url).path
    independently_checked = {"1297902263609", eventbrite_booking_id(CASTLE_OPEN_MIC), eventbrite_booking_id(CASTLE_HOLIDAY_BOOKING)}
    holiday_day = date(2026, 12, 18)
    entries = []
    unverified = set()
    withdrawn = set()
    postponed_id = "2005594948480"
    # The issuer confirmed this exact booking was postponed.
    withdrawn_booking_ids = (postponed_id,) if castle else ()
    for item in rows:
        tickets = squarespace_registrations(item, source.url, castle=True) if castle else set()
        booking_ids = {booking_id for link in tickets if (booking_id := eventbrite_booking_id(link))}
        if booking_ids & (independently_checked | {postponed_id}):
            continue
        url = web_link(urljoin(source.url, item.get("fullUrl") or "")) if castle else ""
        if castle and urlsplit(url).path.rstrip("/") == holiday_path:
            # A reused page can still link to a previously verified separate booking.
            unverified.update(tickets)
            continue
        title = plain(item["title"])
        description = plain(item.get("excerpt") or item.get("body"))
        if castle and not tickets and words(status_title(title)[1]) in {"brew n laughs", "brews and laughs", "brews laughs"}:
            continue
        location = item.get("location") or {}
        name = location.get("addressTitle", "")
        street = plain(location.get("addressLine1"))
        area = plain(location.get("addressLine2"))
        if street and source.venue.town and re.fullmatch(r"[A-Za-z .'-]+", area):
            area = f"{area}, {source.venue.state}"
        address = ", ".join(part for part in (street, area) if part)
        if (SQUARESPACE_HOURS.match(title)
                or (castle and (castle_closure_label(title)
                                or venue_hours_notice(title, description, status=status_title(title)[0])))
                or (not castle and online_only(title, f"{name} {address}"))):
            continue
        published_venue = place(name, address, source.venue, location.get("markerLat"), location.get("markerLng"))
        zone = venue_timezone(published_venue.state)
        start = datetime.fromtimestamp(item["startDate"] / 1000, zone)
        end = datetime.fromtimestamp(item["endDate"] / 1000, zone)
        if not castle:
            url = web_link(urljoin(source.url, item["fullUrl"]))
        if not item.get("fullUrl") or not url or not title:
            raise ValueError("Squarespace collection event is missing its title or URL")
        postponed_page = castle and urlsplit(url).path.rstrip("/") == "/calendar/its-a-date-2"
        if end.date() < today:
            continue
        if postponed_page and not tickets:
            continue
        if castle and online_only(title, f"{name} {address}"):
            continue
        ticket = ""
        price = visible_price(description)
        doors = age = ""
        key = url
        if source.feed and source.venues:
            label = words(plain(name))
            if source.id == "idle-hands":
                body = words(plain(item.get("body")))
                event_name = words(title)
                if re.search(r"\b(?:bar crawl|pub crawl|multiple venues|several venues)\b", f"{event_name} {body}"):
                    continue
                if not street:
                    if (event_name != "mimi s chuka diner" or label not in {"", "idle hands craft ales"}
                            or "join mimi s chuka diner in the taproom" not in body):
                        continue
                    label = "idle hands craft ales"
            venue = source.venues.get(label)
            if venue is None or not squarespace_taproom_address(venue, street, area, castle=castle):
                continue
            if castle and not street:
                continue
            if not castle:
                tickets = squarespace_registrations(item, url, castle=False)
            ticket = next(iter(tickets)) if len(tickets) == 1 else ""
            if castle:
                path = urlsplit(url).path
                verified = CASTLE_ADMISSION.get((start.date().isoformat(), path))
                if len(tickets) > 1:
                    eventbrite_urls = {eventbrite_registration_url(link) for link in tickets}
                    if len(eventbrite_urls) == 1 and "" not in eventbrite_urls:
                        ticket = eventbrite_urls.pop()
                    elif verified and all(castle_direct_registration_matches(link, verified[:2])
                                          for link in map(urlsplit, tickets)):
                        ticket = f"https://{verified[0]}{verified[1]}"
                event_name = words(status_title(title)[1])
                postponed_copy = (start.date() == date(2026, 12, 30) and label == "south boston taproom"
                                  and event_name == "it s a date")
                if not ticket and (postponed_copy or postponed_page or event_name in {
                        "brew n laughs", "brews and laughs", "brews laughs"}):
                    continue
                if postponed_page:
                    key = eventbrite_registration_url(ticket) or ticket
                body = plain(item.get("body"))
                description = description or body
                price = price or visible_price(body)
                if re.search(r"\b(?:free to play|free, non-ticketed event)\b", body, re.I):
                    price = "Free"
                elif re.search(r"\breserve your free ticket\b", body, re.I) and ticket:
                    price = "Free with registration"
                elif "10 donation for each 4 6 picture" in words(body):
                    price = "By donation ($10 per 4 × 6 photo)"
                if end.date() > start.date() or end.strftime("%H:%M") > "20:00":
                    age = "21+ to enter after 8 p.m."
                issuer = urlsplit(ticket)
                verified_id = eventbrite_booking_id(f"https://{verified[0]}{verified[1]}") if verified else ""
                if verified and (castle_direct_registration_matches(issuer, verified[:2])
                                 or (verified_id and eventbrite_booking_id(ticket) == verified_id
                                     and not registration_parameters(issuer))):
                    price, doors, age = verified[2:]
                    if path == "/calendar/skip-the-small-talk-1":
                        start = datetime.combine(start.date(), time(19), EASTERN)
                        end = start.replace(hour=21)
                        description = f"{description} The organizer lists check-in at 6:45 p.m. and the program from 7 to 9 p.m.".strip()
                if castle_during_closure(venue, start, end, closures):
                    withdrawn.add(key)
                    continue
        else:
            venue = published_venue
        if source.id == "whiskey-acres" and (announced := re.search(r"\btrivia starts at\s+(.+)", description, re.I)):
            if clock := clock_time(announced[1]):
                game = datetime.combine(start.date(), time.fromisoformat(clock), zone)
                if start < game < end:
                    doors, start = start.strftime("%H:%M"), game
        event = record(source, key, url, title, start, end=end, venue=venue, description=description,
                       price=price, ticket=ticket, doors=doors, age=age)
        if (source.id == "idle-hands" and event.start_date == "2026-12-16"
                and urlsplit(url).path == "/events/sips-sparks-speed-dating-2-en92w-83pt8"
                and urlsplit(ticket).hostname in {"eventbrite.com", "www.eventbrite.com"}
                and urlsplit(ticket).path.endswith("-2005063647344")):
            # The organizer confirms paid tiers and directs attendees to the checkout for current prices.
            event = replace(event, price_kind="paid", price_text="Paid registration (price varies)",
                            age="Designed for women 40+ and men under 40")
        entries.append(event)
    status_updates = [event for event in entries if event.status in {"cancelled", "postponed"}] if castle else []
    if status_updates:
        entries = [event for event in entries if event.status not in {"cancelled", "postponed"}]
    if castle:
        venue = source.venues["south boston taproom"]
        for url, ticket, day, finish, title, price, doors, description in (
                (CASTLE_OPEN_MIC, CASTLE_OPEN_MIC, date(2026, 12, 14), 22, "Brew-N-Laughs", "Free", "",
                 "Free open mic comedy hosted by Castle Island Brewing."),
                (holiday_url, CASTLE_HOLIDAY_BOOKING, holiday_day, 23, "Don't Drown Comedy Show",
                 "Free with registration", "18:30", "Free holiday comedy at Castle Island Brewing's South Boston taproom.")):
            start = datetime.combine(day, time(19), EASTERN)
            end = datetime.combine(day, time(finish), EASTERN)
            if today > day:
                continue
            status = castle_booking_status(
                ticket, venue, start.replace(tzinfo=None).isoformat(), end.replace(tzinfo=None).isoformat())
            if status is None:
                unverified.add(url)
            elif status == CASTLE_BOOKING_MISMATCH:
                withdrawn.add(url)
            elif status not in {"cancelled", "postponed"} and castle_during_closure(venue, start, end, closures):
                withdrawn.add(url)
            else:
                event = record(source, url, url, title, start, end=end, venue=venue, ticket=ticket, price=price,
                               status=status, description=description, doors=doors, age="21+ to enter after 8 p.m.")
                (status_updates if status in {"cancelled", "postponed"} else entries).append(event)
    if castle and (accepts := source_listing_filter(source)):
        entries = [event for event in entries if accepts(event.title, event.url, event.start_date)]
    snapshot = dated_snapshot(entries, today)
    return replace(snapshot, listings=(*snapshot.listings, *status_updates),
                   unverified_keys=tuple(sorted(unverified)),
                   withdrawn_keys=tuple(sorted(withdrawn.difference(unverified, (event.key for event in entries)))),
                   withdrawn_booking_ids=withdrawn_booking_ids,
                   booking_aliases=((holiday_url, CASTLE_HOLIDAY_BOOKING),) if castle and today <= holiday_day else ())


def castle_direct_registration_matches(issuer, verified):
    return (issuer.hostname, issuer.path) == verified and not registration_parameters(issuer)


def castle_booking_status(url, venue, start, end):
    try:
        doc = html(url)
        page = embedded_json(doc, "__NEXT_DATA__").get("props", {}).get("pageProps", {}).get("context", {})
    except (AttributeError, HTTPException, OSError, TypeError, ValueError):
        return None
    if not isinstance(page, dict):
        return None
    booking = page.get("basicInfo") or {}
    booking_id = eventbrite_booking_id(url)
    if (not isinstance(booking, dict) or not booking_id or eventbrite_booking_id(booking.get("url")) != booking_id
            or booking.get("isParentEvent") is not False):
        return None
    venue_matches = castle_booking_venue_matches(booking, venue)
    clock_matches = castle_booking_clock_matches(booking, start, end)
    if venue_matches is False:
        return CASTLE_BOOKING_MISMATCH
    if venue_matches is None:
        return CASTLE_BOOKING_MISMATCH if clock_matches is False else None
    sales = page.get("salesStatus") or {}
    claimed_status = {str(booking.get("status"))}
    if isinstance(sales, dict):
        claimed_status.add(str(sales.get("messageCode")))
    if status := castle_booking_cancellation(claimed_status):
        return status
    direct = []
    for event in schema_events(doc):
        published = event.get("offers") or []
        offers = [offer for offer in (published if isinstance(published, list) else [published])
                  if isinstance(offer, dict) and eventbrite_booking_id(offer.get("url")) == booking_id]
        event_url = event.get("url")
        if eventbrite_booking_id(event_url) == booking_id or (not event_url and offers):
            claimed_status.add(str(event.get("eventStatus", "")).rsplit("/", 1)[-1])
        try:
            clock = local_parts(event["startDate"])
        except (AttributeError, TypeError, ValueError):
            continue
        if clock == local_parts(start):
            direct.extend(offers)
    if status := castle_booking_cancellation(claimed_status):
        return status
    if clock_matches is False:
        return CASTLE_BOOKING_MISMATCH
    if clock_matches is None or not isinstance(sales, dict):
        return None
    if str(booking.get("status")) not in {"live", "started"}:
        return None
    # Registration can end before the event. The dated event's status and free admission remain separate facts.
    if booking.get("isFree") is not True or (not direct and sales.get("salesStatus") != "sales_ended"):
        return None
    for offer in direct:
        prices = [offer["price"]] if "price" in offer else [offer.get("lowPrice"), offer.get("highPrice")]
        if offer.get("priceCurrency") != "USD" or not all(re.fullmatch(r"0+(?:\.0+)?", str(price)) for price in prices):
            return None
    return "sold out" if sales.get("salesStatus") == "sold_out" else "scheduled"


def castle_booking_clock_matches(booking, start, end):
    complete = True
    for label, expected in (("startDate", start), ("endDate", end)):
        clock = booking.get(label)
        if not isinstance(clock, dict) or not clock.get("timezone") or not isinstance(clock.get("local"), str):
            complete = False
            continue
        try:
            local_time = datetime.fromisoformat(clock["local"]).isoformat(timespec="seconds")
        except ValueError:
            complete = False
            continue
        if local_time != expected or clock["timezone"] != EASTERN.key:
            return False
    return True if complete else None


def castle_booking_venue_matches(booking, venue):
    place = booking.get("venue")
    address = place.get("address") if isinstance(place, dict) else None
    lines = address.get("localizedMultiLineAddressDisplay") if isinstance(address, dict) else None
    if (not isinstance(lines, list) or not lines or not isinstance(lines[0], str) or not lines[0]
            or not isinstance(city := address.get("city"), str) or not city or not address.get("region")):
        return None
    return squarespace_taproom_address(venue, lines[0], city, castle=True) and address["region"] == venue.state


def castle_booking_cancellation(statuses):
    if statuses & {"event_canceled", "event_cancelled", "EventCancelled", "canceled", "cancelled"}:
        return "cancelled"
    if statuses & {"event_postponed", "EventPostponed", "postponed"}:
        return "postponed"
    return None


def castle_closure_label(title):
    title = words(title)
    if title in {"norwood closed", "norwood taproom closed"}:
        return "Castle Island Brewing · Norwood"
    if title in {"southie taproom closing early at 3pm", "southie closed all day"}:
        return "Castle Island Brewing · South Boston"
    return ""


def castle_closures(rows, venues):
    for item in rows:
        title = plain(item.get("title"))
        label = castle_closure_label(title)
        all_day = bool(label) or "all day" in words(title)
        early = bool(re.search(r"\b(?:clos(?:e|es|ing) (?:early|at)|early clos(?:e|ing|ure))\b", words(title)))
        if not label:
            if not venue_hours_notice(title) or (not early and "closed" not in words(title).split()):
                continue
            location = item.get("location") or {}
            venue = venues.get(words(plain(location.get("addressTitle"))))
            street = plain(location.get("addressLine1"))
            if not (venue and street and
                    squarespace_taproom_address(venue, street, plain(location.get("addressLine2")), castle=True)):
                continue
            label = venue.name
        start, end = (datetime.fromtimestamp(item[field] / 1000, EASTERN).replace(microsecond=0)
                      for field in ("startDate", "endDate"))
        if early:
            clock = clock_time(title)
            start = datetime.combine(start.date(), time.fromisoformat(clock), EASTERN) if clock else end
            end = datetime.combine(start.date() + timedelta(days=1), time.min, EASTERN)
        elif all_day:
            # Unqualified taproom closures apply for the whole marked day.
            start = datetime.combine(start.date(), time.min, EASTERN)
            end = datetime.combine(end.date() + timedelta(days=1), time.min, EASTERN)
        yield label, start, end


def castle_during_closure(venue, start, end, closures):
    return any(label == venue.name and (first <= start < last or start < first < end)
               for label, first, last in closures)


def squarespace_taproom_address(venue, street, locality, *, castle=False):
    area = re.sub(r" \d{5}(?: \d{4})?$", "", words(locality))
    town, state = words(venue.town), venue.state.lower()
    full_state = {"ma": "massachusetts", "nh": "new hampshire"}.get(state, state)
    places = {town, f"{town} {state}"}
    if castle:
        places.add(f"{town} {full_state}")
    if (town, street_key(venue.street)) == ("boston", "10 old colony ave"):
        places.update({"south boston", f"south boston {state}", f"south boston {full_state}"})
    return (not street or street_key(street) == street_key(venue.street)) and (not locality or area in places)


def squarespace_registrations(item, url, *, castle):
    tickets = set()
    for field in ("body", "excerpt"):
        body = BeautifulSoup(item.get(field) or "", "html.parser")
        for anchor in body.select("a[href]"):
            try:
                href = web_link(urljoin(url, anchor["href"]))
            except ValueError:
                continue
            if not href:
                continue
            label = anchor.get_text(" ", strip=True)
            if castle:
                issuer = urlsplit(href)
                if issuer.hostname in {"eventbrite.com", "www.eventbrite.com"} and issuer.path.startswith("/e/"):
                    tickets.add(href)
                    continue
                preceding = next((part for part in anchor.previous_siblings if str(part).strip()), "")
                label = f"{plain(str(preceding))} {label}"
            if re.search(r"\b(?:tickets?|register|registration|reserve)\b", label, re.I) or (
                    castle and re.search(r"\bsign up\b", label, re.I)):
                tickets.add(href)
    return tickets


SHOPIFY_DATE = r"([A-Za-z]{3,9}\s+\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(20\d{2}))?"


def shopify_workshop_year_agrees(url, day):
    try:
        description = text(html(url), ".product__description")
        shown = re.search(r"\bDate:\s*(?:([A-Za-z]+),\s*)?" + SHOPIFY_DATE, description, re.I)
        if not shown or not shown[3]:
            return False
        weekday = shown[1].casefold() if shown[1] else None
        if weekday and weekday not in {calendar.day_name[day.weekday()].casefold(), calendar.day_abbr[day.weekday()].casefold()}:
            return False
        return date_on_page(f"{shown[2]}, {shown[3]}", day) == day
    except PublisherBackoff:
        raise
    except HTTPError as exc:
        if is_rate_limit(exc):
            raise
        return False
    except (URLError, TimeoutError, ValueError):
        return False


def shopify_workshops(source, today):
    """Read dated products from a dedicated collection or a featured workshop shelf."""
    page = html(source.feed or source.url)
    grid = page.select_one("#product-grid")
    featured = False
    if grid is None and source.feed and urlsplit(source.feed).path in ("", "/"):
        for section in page.select(".collection"):
            if re.search(r"\b(?:classes|workshops|events)\b", text(section, ".collection__title"), re.I):
                grid = section.select_one("ul.product-grid")
                if grid is not None:
                    featured = True
                    break
    if grid is None and not page.select_one(".collection--empty"):
        raise ValueError("Shopify workshop collection is missing its product grid")
    supplements = {}
    for listing in dated_schedule(source, today).listings:
        key = f"{listing.url}#{listing.start_date}T{listing.start_time}"
        supplements[key] = replace(listing, key=key, supplemental=True)
    entries = {}
    cards = grid.select(":scope > li") if grid is not None else []
    if len(cards) > 100:
        raise ValueError("Unexpected number of Shopify workshop products")
    for card in cards:
        anchor = card.select_one(".card__heading a[href]")
        if anchor is None:
            continue
        title, _, schedule = anchor.get_text(" ", strip=True).rpartition(" // ")
        shown = re.fullmatch(SHOPIFY_DATE + r",?\s+(.+)", schedule, re.I)
        url = urljoin(source.url, anchor["href"])
        parts = urlsplit(url)
        if not title or not shown or not web_link(url) or parts.hostname != urlsplit(source.url).hostname:
            continue
        if not re.fullmatch(r"/(?:collections/[^/]+/)?products/[^/]+/?", parts.path):
            continue
        url = urljoin(source.url, "/products/" + parts.path.rstrip("/").rsplit("/", 1)[-1])
        caption = f"{shown[1]}, {shown[2]}" if shown[2] else shown[1]
        day = date_on_page(caption, today)
        start, end = workshop_times(day, shown[3])
        if not start:
            continue
        key = f"{url}#{start}"
        supplement = supplements.get(key)
        # A yearless title near New Year may be a stale or mistyped product.
        if (not shown[2] and day.year > today.year and supplement is None
                and not shopify_workshop_year_agrees(url, day)):
            print(f"Skipped {source.id} workshop with an unconfirmed year: {url}", flush=True)
            continue
        price = text(card, ".price--on-sale .price-item--sale") or text(card, ".price__regular .price-item--regular")
        if amount := re.search(r"\$\s*(\d[\d,]*(?:\.\d{2})?)", price):
            price = "Free" if amount[1] in ("0", "0.00") else amount[0]
        status = "sold out" if any(b.get_text(" ", strip=True).casefold() == "sold out" for b in card.select(".badge")) else "scheduled"
        if supplement is None:
            entries[key] = record(source, key, url, title, start, end=end, price=price, ticket=url, status=status,
                                  category=source.category)
            continue
        end_date, end_time = local_parts(end) if end else (supplement.end_date, supplement.end_time)
        kind, label, minimum, maximum = price_fields(price or supplement.price_text)
        entries[key] = replace(supplement, end_date=end_date, end_time=end_time, price_kind=kind,
                               price_text=label, price_min=minimum, price_max=maximum,
                               ticket_url=supplement.ticket_url or url,
                               status=supplement.status if supplement.status in {"cancelled", "postponed"} else status)
    if cards and not (entries or supplements):
        raise ValueError("Shopify workshop collection has no verified event times")
    # A featured shelf can omit future classes which still appear in the full collection.
    through = (today - timedelta(days=1) if featured else
               max((date.fromisoformat(item.start_date) for item in entries.values()), default=today))
    for key, listing in supplements.items():
        entries.setdefault(key, listing)
    return Snapshot(tuple(entries.values()), through)


DETAIL_SELECTORS = {
    "schema-index": (None, None, "href"),
    "library-calendar": ('article.node--view-mode-upcoming a.lc-event__link[href^="/event/"]', None, "href"),
    "bandzoogle": ('[data-share-dialog-url-value*="/event/"]', None, "data-share-dialog-url-value"),
    "wix-events": ('a[href*="/event-details/"]', 'a[data-hook="rsvp-button"][href]', "href"),
    "structured-details": ('a.wpem-event-action-url[href*="/concerts/"]',
                           'a[href*="tickets.grotonhill.org"], a[href*="evenue.net"], a[href*="etix.com"]', "href"),
}


def embedded_json(doc, identifier):
    script = doc.find("script", id=identifier)
    return json.loads(script.get_text()) if script else {}


def wix_calendar_links(source, doc):
    app = embedded_json(doc, "wix-warmup-data").get("appsWarmupData", {}).get(WIX_EVENTS_APP, {})
    included = set(map(words, source.include_titles))
    for widget in app.values():
        if not isinstance(widget, dict):
            continue
        for item in widget.get("events", {}).get("events", ()):
            slug = item.get("slug", "")
            if re.fullmatch(r"[a-z0-9-]+", slug) and (not included or words(plain(item.get("title"))) in included):
                yield f"/event-details-registration/{slug}"


def wix_occurrence_links(url, doc):
    data = embedded_json(doc, "wix-warmup-data")
    event_app = data.get("appsWarmupData", {}).get(WIX_EVENTS_APP, {})
    slots = event_app.get("EventsPageInitialState", {}).get("upcomingOccurrencesSuggestions", ())
    parent = url.rsplit("/", 1)[0]
    return [f"{parent}/{slot['slug']}" for slot in slots if re.fullmatch(r"[a-z0-9-]+", slot.get("slug", ""))]


def structured_details(source, today):
    detail_selector, ticket_selector, attribute = DETAIL_SELECTORS[source.adapter]
    index_doc = html(source.feed or source.url) if source.id == "nh-andover-hub" else None
    hub_free = index_doc is not None and "Unless otherwise noted, events are free" in index_doc.get_text(" ", strip=True)
    pages = detail_pages(source, source.listing_links or detail_selector, attribute=attribute, index_doc=index_doc)
    if source.adapter == "wix-events":
        known = {urlsplit(url).path for url, _ in pages}
        links = [target for url, doc in pages for target in wix_occurrence_links(url, doc)
                 if urlsplit(target).path not in known]
        if links:
            pages.extend(read_details(source.url, links, html))
    entries = []
    for url, doc in pages:
        if source.id == "nh-andover-hub" and "Registration is closed" in doc.stripped_strings:
            continue
        for listing in structured_listings(source, url, doc, ticket_selector):
            if source.id == "nh-andover-hub":
                listing = andover_hub_details(source, listing, doc, hub_free)
            entries.append(listing)
    # An event index may show only the first page of listings.
    return dated_snapshot(entries, today)


def andover_hub_details(source, listing, doc, hub_free):
    if listing.venue.key != source.venue.key or words(listing.venue.name) != "at the andover hub":
        return listing
    body = doc.get_text(" ", strip=True)
    about = body.partition("About the event")[2].partition("Share this event")[0]
    notes = []
    free = False
    if listing.title == "Board Game Club" and "on a drop-in or regular basis" in about:
        notes.append("Drop-ins are welcome.")
        free = hub_free
    if listing.title == "Fiber Arts Group" and "The group is drop-in, no charge" in about:
        free = True
        notes.append("Drop in to work on a needlecraft project or to chat.")
        if "for the first time, we suggest contacting" in about:
            notes.append("The organizer suggests checking ahead before a first visit.")
        if "steep stairs" in about:
            notes.append("The supplies closet is upstairs via steep stairs.")
    notes.append("The Hub describes the building as universally accessible.")
    terms = f"{listing.description} {about}".replace("no charge", "")
    cost = re.search(r"\$|\b(?:fees?|charges?|paid|costs?|purchase|donation required|minimum donation)\b", terms, re.I)
    if listing.price_kind == "unknown" and not listing.price_text and free and not cost:
        listing = replace(listing, price_kind="free", price_text="Free", price_min=0, price_max=0)
        if hub_free:
            notes.append("Donations are welcome.")
    return replace(listing, venue=replace(listing.venue, name=source.venue.name),
                   description=" ".join(filter(None, (listing.description, *notes)))[:4500])


def baker_library_details(listing, doc, url):
    body = doc.get_text(" ", strip=True)
    notes = []
    if room := text(doc, ".lc-event-room"):
        notes.append(f"Meets in the {room}.")
    registration = "Registration is required for this event." in body
    if registration:
        notes.append("Registration is required.")
        if deadline := re.search(r"Registration (?:will close|closed) on [A-Za-z]+ \d{1,2}, \d{4} @ \d{1,2}:\d{2}[ap]m", body):
            notes.append(deadline[0].replace(" @ ", " at ") + ".")
    return replace(listing, ticket_url=listing.ticket_url or (url if registration else ""),
                   description=" ".join(filter(None, (listing.description, *notes)))[:4500])


def eventbrite_enrollments(doc, opening):
    anchor = datetime.fromisoformat(opening).date()
    pattern = re.compile(
        r"^(?:advanced\s+)?([A-Za-z]+)\s+(?:morning|afternoon|evening|night)\s*:\s*"
        r"(\d{1,2})/(\d{1,2})\s*[-–]\s*\d{1,2}/\d{1,2}\s+(.+)$", re.I)
    sessions = []
    for paragraph in doc.select("main p"):
        if match := pattern.fullmatch(paragraph.get_text(" ", strip=True)):
            weekday, month, day, clock = match.groups()
            label = f"{weekday}, {calendar.month_name[int(month)]} {day}"
            first = date_on_page(label, anchor)
            start, end = workshop_times(first, clock)
            if not start or abs(first - anchor).days > 45:
                raise ValueError("Eventbrite course date conflicts with the organizer schedule")
            sessions.append((start, end or ""))
    return list(dict.fromkeys(sessions))


def fairmount_sessions(source, series):
    # Each start has its own booking, including sold-out slots on otherwise open dates.
    endpoint = f"https://www.eventbrite.com/api/v3/series/{series}/events/?expand=ticket_availability,venue,ticket_classes"
    seen = set()
    for page in range(1, 21):
        result = get_json(f"{endpoint}&page={page}")
        for event in result["events"]:
            url = event["url"]
            if (event["series_id"] != series or event["organizer_id"] != "30912413717"
                    or eventbrite_booking_id(url) != event["id"] or url in seen):
                raise ValueError("Unexpected Fairmount series booking")
            seen.add(url)
            if event["status"] != "live" or not event["listed"] or event["online_event"]:
                continue
            address = event["venue"]["address"]
            venue = Venue(event["venue"]["name"], address["address_1"], address["city"], address["region"])
            if venue.key != source.venue.key:
                raise ValueError("Unexpected Fairmount session location")
            tickets = event["ticket_availability"]
            low, high = tickets["minimum_ticket_price"], tickets["maximum_ticket_price"]
            description = event["description"]["text"]
            age = ""
            if series == "2006127136268" and any("7 & Over" in t["name"] for t in event["ticket_classes"]):
                age = "Kids and teens 7+"
                description += " Parents must check in and stay with children 10 and under."
            elif series == "2006126944695":
                description += " Tickets required for ages 2 and up."
            elif series == "2004529408421":
                description += " Arrive 10–15 minutes before your ride."
            yield record(source, event["id"], url, event["name"]["text"], event["start"]["utc"],
                         end=event["end"]["utc"], venue=venue, ticket=url, description=description, age=age,
                         minimum=low["major_value"], maximum=high["major_value"],
                         status="sold out" if tickets["is_sold_out"] else "scheduled")
        if not result["pagination"]["has_more_items"]:
            if len(seen) != result["pagination"]["object_count"]:
                raise ValueError("Incomplete Fairmount schedule")
            return
    raise ValueError("Unexpected number of Fairmount schedule pages")


def eventbrite_organizer(source, today):
    index = html(source.feed or source.url)
    upcoming = index.select('[data-testid="organizer-upcoming"] a[class*="event-card-link"][href^="/e/"]')
    data = embedded_json(index, "__NEXT_DATA__").get("props", {}).get("pageProps", {})
    schedules = {urlsplit(item["url"]).path: item for item in data.get("upcomingEvents", ()) if item.get("url")}
    entries = []
    links = (card["href"] for card in upcoming)
    for url, doc in read_details(source.url, links, html):
        event_data = embedded_json(doc, "__NEXT_DATA__").get("props", {}).get("pageProps", {})
        basic = event_data.get("context", {}).get("basicInfo", {})
        if source.id == "fairmount-farm-events" and basic["isSeries"]:
            if not (series := eventbrite_booking_id(url)) or series != basic["seriesId"]:
                raise ValueError("Missing Fairmount series booking")
            entries.extend(fairmount_sessions(source, series))
            continue
        opening = schedules.get(urlsplit(url).path)
        course = re.search(r"\b\d+\s+weeks?\b", text(doc, "h1"), re.I)
        grouped = basic.get("isSeries") or course
        if grouped and not opening:
            raise ValueError("Eventbrite registration is missing its next scheduled start")
        start = f"{opening['start_date']}T{opening['start_time']}" if grouped else ""
        sessions = eventbrite_enrollments(doc, start) if course else []
        for session in sessions or [(start, "")]:
            entries.extend(structured_listings(source, url, doc, opening=session))
    return dated_snapshot(entries, today)


def library_schedule(doc, title):
    # Some LibraryCalendar room bookings have a full sidebar but no Event JSON-LD.
    day = text(doc, ".lc-event-info-item--date")
    hours = text(doc, ".lc-event-info-item--time")
    branch = text(doc, ".lc-event-location-address .lc-font-weight-bold")
    street = text(doc, ".lc-event-location-address .lc-address-line--first")
    city = text(doc, ".lc-event-location-address .lc-address-line--second")
    if not (title and branch and re.match(r"\d", street) and re.fullmatch(r"[^,]+,\s+[A-Z]{2}\s+\d{5}", city)):
        return None
    if not re.fullmatch(r"\d{1,2}:\d{2}[ap]m\s*[–-]\s*\d{1,2}:\d{2}[ap]m", hours, re.I):
        return None
    date_format = "%A, %B %d, %Y"
    start_day = datetime.strptime(day, date_format).date()
    if start_day.strftime("%A") != day.split(",")[0]:
        raise ValueError("Library weekday does not match the published date")
    start, end = workshop_times(start_day, hours)
    return {"name": title, "startDate": start, "endDate": end,
            "location": {"name": branch, "address": f"{street}, {city}"},
            "description": text(doc, ".lc-event-content .field--name-body")}


def structured_listings(source, url, doc, ticket_selector=None, *, opening=("", "")):
    events = list(schema_events(doc))
    if not events and source.adapter == "library-calendar":
        title = text(doc, "h1")
        # LibraryCalendar also links all-day branch closures from its events list.
        if doc.select_one(".node--type-lc-closing.node--view-mode-full"):
            return
        # Nantucket omits structured dates for sessions in its Online room.
        if (text(doc, ".lc-event-room").casefold() == "online"
                and not text(doc, ".lc-event-location-address")):
            return
        if online_only(title, "") or venue_hours_notice(title):
            return
        if event := library_schedule(doc, title):
            events.append(event)
    if not events:
        schedule = text(doc, '[data-hook="event-full-date"]') if source.adapter == "wix-events" else ""
        if re.match(r"^(?:every\b|all season long\b)", schedule, re.I):
            return
        raise ValueError(f"Event detail has no structured schedule: {url}")
    for event in events:
        if source.adapter == "library-calendar" and LIBRARY_ADMIN.search(plain(event.get("name"))):
            continue
        if (source.id == "new-bedford-lawler-library" and text(doc, ".event_category") == "NonLibrary"
                and event.get("name") == "Lawler: Girl Scouts Troop # 76110" and not event.get("description")):
            # The troop's room booking has no invitation to the public.
            continue
        if opening[0]:
            # The detail page can span a series of independently booked starts.
            event = dict(event, startDate=opening[0], endDate=opening[1])
        if listing := schema_listing(source, event, url):
            if source.id == "nh-bow-baker-library":
                listing = baker_library_details(listing, doc, url)
            if source.id == "ma-lakeville-library-whofi":
                # The gallery booking has no public invitation. The Select Board usually meets
                # at the police station and has no dated notice confirming a change of venue.
                if not listing.description and (listing.title, listing.start_date, urlsplit(url).path) in {
                    ("Gallery Reception", "2027-01-11", "/calendar/event/585977"),
                    ("Select Board", "2027-01-05", "/calendar/event/465780"),
                }:
                    continue
                audience = text(doc, ".event_age")
                # The creative journaling class explicitly welcomes teens despite the adult tag.
                if (audience == "Adult (Ages 19+)" and "Adults/Teens 16+" in listing.title
                        and "Must be 16+ to attend" in listing.description):
                    audience = "Adults and teens (Ages 16+)"
                if "(Ages " in audience or audience == "All Ages":
                    listing = replace(listing, age=audience)
            if address := doc.select_one(".event-details__location .address"):
                first = text(address, ".address-line1")
                second = text(address, ".address-line2")
                street = next((part for part in (first, second) if re.match(r"\d+\s", part)), "")
                town = text(address, ".locality")
                state = text(address, ".administrative-area")
                if street and town and state:
                    name = first if second == street else listing.venue.name
                    listing = replace(listing, venue=replace(listing.venue, name=name, street=street,
                                                             town=town, state=state))
            if (source.adapter == "bandzoogle" and not listing.venue.street
                    and re.search(r"\blive on the air\b", listing.description, re.I)):
                continue
            ticket = link(doc, ticket_selector, url) if ticket_selector else ""
            key = f"{listing.key}#{listing.start_date}T{listing.start_time}"
            description = "" if source.adapter == "schema-index" and not source.official else listing.description
            if source.adapter == "eventbrite-organizer":
                offers = event.get("offers") or []
                offers = offers if isinstance(offers, list) else [offers]
                sold_out = offers and all(str(offer.get("availability", "")).rsplit("/", 1)[-1] in ("SoldOut", "OutOfStock")
                                          for offer in offers)
                if sold_out and listing.status == "scheduled":
                    listing = replace(listing, status="sold out")
                ticket = listing.url
            yield replace(listing, key=key, ticket_url=listing.ticket_url or ticket, description=description)


def fenway_concerts(source, listings, today):
    # These Platinum offers are seat tiers for the same three concerts.
    july = {"2027-07-27": "foo-fighters", "2027-07-30": "fall-out-boy", "2027-07-31": "slipknot"}
    kahan_title = "Noah Kahan: The Last Of The Bugs World Tour"
    kahan = {}
    for show in listings:
        if show.title == "2027 PREMIUM SEASON TICKETS WAITLIST":
            continue
        if show.title == kahan_title and show.start_date.startswith("2027-"):
            kahan[show.start_date] = show
            continue
        artist = july.get(show.start_date)
        if artist and words(show.title).startswith(artist.replace("-", " ")):
            if show.title.endswith(" - Platinum Tickets"):
                continue
            url = f"{source.url}/{artist}"
            ticket = link(html(url), 'a[href^="https://mlb.tickets.com/?"][href*="pid="]', url)
            if not ticket:
                raise ValueError("Missing Fenway primary booking")
            show = replace(show, url=url, ticket_url=ticket)
            if artist == "fall-out-boy" and show.start_time == "17:30" and any(
                    other.title == show.title + " - Platinum Tickets" and other.start_date == show.start_date
                    and other.start_time == "17:00" for other in listings):
                # Neither publisher labels the earlier start as doors.
                show = replace(show, start_time="17:00", description=(
                    "Ticketmaster lists 5 p.m. for Platinum tickets. Live Nation lists 5:30 p.m. "
                    "for the same concert."))
        yield show
    if today > date(2027, 6, 22):
        return

    # Ticketmaster omits the last two nights. The ballpark gives doors and show time,
    # while the artist's tour widget distinguishes sold-out nights from available ones.
    url = source.url + "/noah-kahan"
    doc = html(url)
    schedule = plain(doc.get_text(" ", strip=True))
    times = re.search(r"Doors: ([^|]+)\| Show time: (\d+(?::\d+)? [ap]\.m\.)", schedule, re.I)
    if not times or not clock_time(times[1]) or "June 21-22, 2027" not in schedule:
        raise ValueError("Missing Fenway 2027 concert times")
    tour = get_json("https://cdn.seated.com/api/tour/1740c82f-a348-4c81-a887-456f80d7235c?include=tour-events")
    sold = {item["starts-at-date-local"] for row in tour["included"] if row["type"] == "tour-events"
            and (item := row["attributes"])["venue-name"] == "Fenway Park" and item["is-sold-out"]}
    tickets = {}
    for button in doc.select('a[href^="https://mlb.tickets.com/"]'):
        if match := re.fullmatch(r"Buy Tickets \((\d+)/(\d+)\)", button.get_text(strip=True)):
            day = date(2027, int(match[1]), int(match[2])).isoformat()
            tickets[day] = button["href"]
    nights = ("05-29", "05-30", "06-01", "06-02", "06-21", "06-22")
    upcoming = [f"2027-{night}" for night in nights if f"2027-{night}" >= today.isoformat()]
    if len({tickets.get(day) for day in upcoming} - {None}) != len(upcoming):
        raise ValueError("Incomplete Fenway ticket dates")
    for day in upcoming:
        ticket = tickets[day]
        status = kahan[day].status if day in kahan else "scheduled"
        if day in sold and status == "scheduled":
            status = "sold out"
        yield record(source, f"{url}#{day}", url, kahan_title, day + "T" + clock_time(times[2]),
                     doors=clock_time(times[1]), ticket=ticket, status=status)


def palladium_calendar(source, today):
    # The visible calendar uses the venue's Tixr collection. Its JSON-LD omits shows.
    shows = get_json(urljoin(source.url, "/api/collections?slug=events"))["items"]
    listings = []
    for show in shows:
        if show["status"] != "published":
            continue
        room = show["venueName"].strip()
        if room not in {"The Palladium", "The Palladium Upstairs"}:
            raise ValueError("Unknown Palladium room")
        ticket = web_link(show["ticketLink"])
        if not ticket.startswith("https://www.tixr.com/groups/thepalladium/events/"):
            raise ValueError("Unexpected Palladium ticket link")
        state = show["ticketStatus"].lower()
        status = {"cancelled": "cancelled", "canceled": "cancelled", "sold out": "sold out",
                  "postponed": "postponed"}.get(state, "scheduled")
        amount = show.get("priceFrom")
        price = "Free" if state == "free" else ""
        if amount and float(amount) > 0:
            price = f"From ${amount} before fees"
        restriction = re.search(r"\((18\+|21\+)\)", show["eventName"])
        age = restriction[1] if restriction else ""
        # https://www.tixr.com/groups/thepalladium/events/heated-rivalry-night-215903
        # The Feb 5 booking specifies 18+ even though the venue omits it from the title.
        if not age and show["tixrEventId"] == "215903":
            age = "18+"
        listings.append(record(source, show["tixrEventId"], source.url, show["eventName"], show["startDate"],
                               end=show.get("endDate"), doors=clock_time(show.get("doorsTime") or ""), age=age,
                               venue=replace(source.venue, name=room), ticket=ticket, status=status, price=price))
    if not listings:
        raise ValueError("Empty Palladium calendar")
    return dated_snapshot(listings, today)


PALACE_BOX_OFFICE = "https://palacetheatre.my.salesforce-sites.com/ticket/#/"
# The theater links to a production. Its dated checkouts give the actual venue and prices with fees.
PALACE_SHOWS = {
    ("a0SUg000001OICvMAO", "2026-12-15", "19:00"): ("a0FUg0000043y8bMAA", "Adult $18, ages 6–12 $15"),
    ("a0SUg000001OICvMAO", "2026-12-16", "19:00"): ("a0FUg0000043yADMAY", "Adult $18, ages 6–12 $15"),
    ("a0SUg000001Ng61MAC", "2026-12-13", "14:00"): ("a0FUg000004CvQ1MAK", "$44"),
    ("a0SUg000001Ng61MAC", "2026-12-18", "19:30"): ("a0FUg000004CvUrMAK", "$44"),
    ("a0SUg000001Ng61MAC", "2026-12-19", "14:00"): ("a0FUg000004Cux0MAC", "$44"),
    ("a0SUg000001Ng61MAC", "2026-12-19", "19:30"): ("a0FUg000004CvZhMAK", "$44"),
    ("a0SUg000001Ng61MAC", "2026-12-20", "14:00"): ("a0FUg000004CvRdMAK", "$44"),
}


def palace_show(show, detail):
    booking = link(detail, f'.mec-single-event-description a[href^="{PALACE_BOX_OFFICE}"]', show.url)
    if booking == PALACE_BOX_OFFICE + "instances/a0FUg0000046d9FMAQ":
        # The December 17 improv checkout says this performance is unavailable for purchase.
        return replace(show, ticket_url="")
    production = booking.removeprefix(PALACE_BOX_OFFICE + "events/")
    checked = PALACE_SHOWS.get((production, show.start_date, show.start_time))
    if not checked:
        return replace(show, ticket_url=booking)
    instance, rate = checked
    if show.start_time == show.end_time and show.start_date == show.end_date:
        show = replace(show, end_time="", end_date="")
    kind, label, low, high = price_fields(rate)
    return replace(show, venue=Venue("The Rex Theatre", "23 Amherst Street", "Manchester", "NH"),
                   ticket_url=PALACE_BOX_OFFICE + "instances/" + instance,
                   price_kind=kind, price_text=label, price_min=low, price_max=high)


def structured_class_list(source, today):
    if source.id == "worcester-palladium":
        return palladium_calendar(source, today)
    doc = html(source.feed or source.url)
    events = []
    for page in range(1, 11):
        batch = list(schema_events(doc))
        if not batch:
            raise ValueError("Class page has no structured schedule")
        events.extend(batch)
        if source.id != "mgm-fenway" or not (following := doc.select_one('link[rel="next"]')):
            break
        # Ticketmaster numbers pages from zero and includes the venue slug on next links.
        url = following.get("href", "")
        if page == 10 or not re.fullmatch(
                rf"https://www\.ticketmaster\.com/(?:[a-z0-9-]+/)?venue/9407\?page={page}", url):
            raise ValueError("Unexpected MGM venue pagination")
        doc = html(url)
    if source.id == "nh-palace-theatres":
        # The main calendar stops mid-run. The concert index carries the remaining curtains.
        events.extend(schema_events(html("https://palacetheatre.org/mec-category/icon-series-concert/")))
    entries = {}
    clock = r"\d{1,2}(?::\d{2})?\s*(?:[ap]\.?m\.?)?"
    for item in events:
        label = re.search(rf"(?<![\d/])\b({clock}\s*[-–—]\s*{clock})\b", item["name"], re.I)
        if len(item["startDate"]) == 10 and label:
            day = date.fromisoformat(item["startDate"])
            start, end = workshop_times(day, label[1].strip())
            if start:
                item = dict(item, startDate=start, endDate=end or start)
        if listing := schema_listing(source, item, source.url):
            key = f"{listing.url}#{listing.start_date}T{listing.start_time}"
            offers = item.get("offers") or {}
            status = ("sold out" if listing.status == "scheduled" and isinstance(offers, dict)
                      and str(offers.get("availability", "")).rsplit("/", 1)[-1] == "SoldOut" else listing.status)
            listing = replace(listing, key=key, ticket_url=listing.ticket_url or listing.url, status=status)
            previous = entries.get(key)
            if previous:
                if (previous.title, previous.venue, previous.status) != (listing.title, listing.venue, listing.status):
                    raise ValueError("Conflicting event details for the same link and start time")
                # Some indexes list a series alongside its first session at the same start time.
                if not listing.end_date or (previous.end_date and (previous.end_date, previous.end_time)
                                            <= (listing.end_date, listing.end_time)):
                    continue
            entries[key] = listing
    if source.id == "fenway-park-concerts":
        return dated_snapshot(fenway_concerts(source, entries.values(), today), today)
    if source.id == "nh-palace-theatres":
        accepts = source_listing_filter(source)
        for key, show in entries.items():
            if show.last_day < today.isoformat() or not accepts or not accepts(show.title, show.url, show.start_date):
                continue
            if urlsplit(show.url).hostname != urlsplit(source.url).hostname:
                raise ValueError("Unexpected Palace event host")
            entries[key] = palace_show(show, html(show.url))
    return dated_snapshot(entries.values(), today)


def axs_events(source, today):
    payload = get_json(source.feed)
    if not isinstance(payload.get("events"), list):
        raise ValueError("AXS venue feed is missing its events list")
    entries = []
    for item in payload["events"]:
        if item.get("private") or item.get("publishStatus") != 1:
            continue
        title = plain(item["title"]["eventTitleText"])
        ticketing = item.get("ticketing") or {}
        ticket = web_link(ticketing.get("url"))
        url = web_link(ticketing.get("eventUrl")) or ticket
        if not title or not url:
            raise ValueError("AXS event is missing its title or event URL")
        status = plain(ticketing.get("status")).casefold().replace("canceled", "cancelled")
        location = item["venue"]
        venue = Venue(location["title"], location["address"], location["city"], location["state"])
        entries.append(record(source, item["eventId"], url, title, item["eventDateTimeISO"], venue=venue,
                              description=item.get("description"), ticket=ticket, price=item.get("ticketPrice"),
                              doors=local_parts(item["doorDateTime"])[1] if item.get("doorDateTime") else "",
                              age=plain(item.get("age")),
                              status=status if status in {"cancelled", "postponed", "sold out"} else "scheduled"))
    return dated_snapshot(entries, today)


def national_park(source, today):
    """Read expanded dates for reviewed public programs at known locations."""
    park = urlsplit(source.url).path.split("/")[1]
    last = today + timedelta(days=source.horizon_days - 1)
    entries = []
    for page in range(1, 21):
        query = urlencode(dict(method="getEvents", parkCode=park, dateStart=today, dateEnd=last,
                               expandRecurring="true", pageSize=50, pageNumber=page))
        data = get_json("https://home.nps.gov/common/components/nps/eventcalendar/EventCalendarService.cfc?" + query)
        if data["errors"] or int(data["pageNumber"]) != page:
            raise ValueError("Invalid park calendar response")
        for event in data["data"]:
            day = date.fromisoformat(event["date"])
            # Expanded responses can still contain explicitly cancelled dates.
            cancelled = (event.get("cancelledDateList") or "").split(",")
            if not today <= day <= last or day.isoformat() in map(str.strip, cancelled):
                continue
            if event["siteCode"] != park or (source.include_titles and event["title"] not in source.include_titles):
                continue
            location = words(event["location"])
            if not source.include_titles:
                description = plain(event["description"])
                if (str(event["isFree"]).lower() != "true" or event.get("feeInfo")
                        or re.search(r"\b(private|members.only|invitation only|online only|cancell?ed|postponed)\b",
                                     event["title"] + " " + description, re.I)):
                    continue
                if park == "spar" and not location and "inside the Springfield Armory NHS Museum" in description:
                    location = "springfield armory national historic site museum"
                if location not in source.venues:
                    continue
            venue = source.venues.get(location)
            if not venue:
                raise ValueError("Unrecognized park program location")
            url = "https://www.nps.gov/planyourvisit/event-details.htm?id=" + event["id"]
            # Some paid partner events also have the free flag set.
            price = "Free" if str(event["isFree"]).lower() == "true" and not event.get("feeInfo") else ""
            for slot in event["times"]:
                start = at(day, slot["timeStart"])
                if "T" not in start:
                    raise ValueError("Missing park program start")
                end = at(day, slot["timeEnd"]) if slot.get("timeEnd") else None
                entry = schedule_entry(source, url, event["title"], start, end=end, venue=venue,
                                       description=event["description"], price=price)
                if park != "spar":
                    entry = replace(entry, key=f"{event['id']}:{start}")
                entries.append(entry)
        if page * 50 >= int(data["total"]):
            return Snapshot(tuple(entries), last)
    raise ValueError("Too many park calendar pages")


def modern_events_calendar(source, today):
    # The visible local clocks can disagree with the JSON-LD offsets. Use the
    # date of each grid cell or the list's month heading and printed day.
    cards = html(source.url).select("article.mec-event-article")
    if not cards:
        raise ValueError("Missing Modern Events Calendar listings")
    entries = []
    accepts = source_listing_filter(source)
    for card in cards:
        title = text(card, ".mec-event-title a")
        if not title and card.get_text(strip=True) == "No Events":
            continue
        if cell := card.find_parent(attrs={"data-mec-cell": True}):
            day = datetime.strptime(cell["data-mec-cell"], "%Y%m%d").date()
        else:
            month = re.search(r"\bmec-toggle-(\d{6})-", " ".join(card.get("class", ())))
            label = text(card, ".mec-start-date-label") or f"{text(card, '.event-d')} {text(card, '.event-f')}"
            if not month or not re.fullmatch(r"\d{1,2} [A-Za-z]+", label):
                raise ValueError("Missing calendar month or day")
            number, name = label.split()
            day = datetime.strptime(f"{month[1]} {number}", "%Y%m %d").date()
            if day.strftime("%b") != name[:3]:
                raise ValueError("Event date disagrees with calendar month")
        if day < today or day > today + timedelta(days=source.horizon_days):
            continue
        url = link(card, ".mec-event-title a[href]", source.url)
        if accepts and not accepts(title, url, day.isoformat()):
            continue
        occurrence = parse_qs(urlsplit(url).query).get("occurrence")
        if occurrence and occurrence != [day.isoformat()]:
            raise ValueError("Event link disagrees with calendar date")
        start, end = workshop_times(day, text(card, ".mec-event-time, .mec-time-details"))
        if not title or not url or not start:
            raise ValueError("Incomplete Modern Events Calendar entry")
        entries.append(record(source, f"{url}#{start}", url, title, start, end=end,
                              description=text(card, ".mec-event-description")))
    return dated_snapshot(entries, today)


def spothopper(source, today):
    doc = html(source.url)
    accepts = source_listing_filter(source)
    last = today + timedelta(days=source.horizon_days)
    entries = []

    def add(card, day, title, hours):
        if accepts and not accepts(title, source.url, day.isoformat()):
            return
        # The same template advertises generic holidays at unrelated restaurants.
        # A venue's own NYE show can have the same date but no promotion ID.
        metadata = card.select_one("[data-spot-promotion-id]")
        if metadata and metadata["data-spot-promotion-id"]:
            return
        description = text(card, ".event-info-text")
        if venue_hours_notice(title, description):
            return
        start, end = workshop_times(day, hours)
        if not title or not start:
            raise ValueError("Incomplete SpotHopper calendar entry")
        ticket = link(card, 'a[class*="buy-tickets"][href]', source.url)
        entries.append(record(source, f"{card['id']}:{start}", source.url, title, start, end=end,
                              description=description, ticket=ticket, price=visible_price(description)))

    if days := doc.select(".day-card[data-date]"):
        # The pinboard gives the series start. Only the grid specifies each performance.
        cards = {card["id"]: card for card in doc.select(".event-calendar-card[id]")}
        through = today
        for cell in days:
            day = date.fromisoformat(cell["data-date"])
            if today <= day <= last:
                through = max(through, day)
                for slot in cell.select(".calendar-day-event"):
                    add(cards[slot["data-event-id"]], day, text(slot, ".ev-title"), text(slot, ".ev-time"))
        return Snapshot(tuple(entries), through)

    # List views give just the next date of a series. Do not extrapolate weekly repeats.
    sections = doc.select(".events-holder section[id]")
    if not sections:
        raise ValueError("Missing SpotHopper calendar")
    for section in sections:
        label = re.sub(r"(?<=\d)(st|nd|rd|th)\b", "", text(section, ".event-day"))
        day = date_on_page(label, today)
        if today <= day <= last:
            add(section, day, text(section, "h2"), text(section, ".event-time"))
    return dated_snapshot(entries, today)


def musicidb(source, today):
    doc = html(source.feed)
    cards = doc.select("li.listEvent[id]")
    if not cards and not doc.find("script", string=lambda content: content and ".abSlider" in content):
        raise ValueError("MusicIDB response is missing its event list")
    entries = {}
    through = today
    for card in cards:
        day = datetime.strptime(text(card, "h3.date"), "%a %b %d %Y").date()
        if day < today:
            continue
        title = text(card, "h3.titleofevent > a")
        if not title:
            artists = dict.fromkeys(tag.get_text(" ", strip=True)
                                    for tag in card.select("h3.titleofevent .artistInfoTile h3"))
            title = " / ".join(filter(None, artists))
        event_id = card["id"].removeprefix("event-")
        if not event_id.isdigit():
            raise ValueError("MusicIDB listing is missing its event ID")
        start = at(day, text(card, ".eventLogistics"))
        url = urljoin(source.feed, f"/event/eventDetail.htm?eventId={event_id}")
        logistics = [part.strip() for part in text(card, ".eventLogistics").split("•")]
        price = next((part.removeprefix("Door:").strip() for part in logistics if part.startswith("Door:")), "")
        age = next((part for part in logistics if re.fullmatch(r"All Ages|\d{2}\+", part, re.I)), "")
        description = text(card, ".eventDescription")
        key = f"{event_id}:{start}"
        entries[key] = record(source, key, url, title, start, description=description, age=age,
                              price=price or visible_price(description), ticket=link(card, "a.ticketsLink[href]", url))
        through = max(through, day)
    return Snapshot(tuple(entries.values()), through)


def planevently(source, today):
    entries = []
    for page in range(1, 5):
        query = urlencode({"limit": 50, "page": page})
        payload = get_json(f"{source.feed}?{query}")
        if not payload.get("success") or payload.get("page") != page or not isinstance(payload.get("data"), list):
            raise ValueError("PlanEvently response is missing its upcoming event page")
        for item in payload["data"]:
            start, end = item["startTime"], item.get("endTime")
            key = f"{item['_id']}:{start}"
            if item.get("isAllDay"):
                start = local_parts(start)[0]
                end = local_parts(end)[0] if end else None
            category = "Music" if item.get("category") == "live_music" else None
            description = item.get("description") or ""
            price = "Free" if item.get("isFree") is True else visible_price(description)
            entries.append(record(source, key, source.url, item["title"], start, end=end,
                                  category=category, description=description, price=price))
        if not payload["hasMore"]:
            break
    through = max((date.fromisoformat(entry.start_date) for entry in entries), default=today)
    if payload["hasMore"]:
        through = max(today, through - timedelta(days=1))
    return Snapshot(tuple(entries), through)


def eventscalendar(source, today):
    data = get_json(source.feed)["project"]["data"]
    category_names = {option["id"]: option["name"] for group in data.get("categories", [])
                      for option in group.get("options", [])}
    entries = []
    through = today
    for item in data["events"]:
        day = date.fromisoformat(item["startDate"])
        end_day = date.fromisoformat(item.get("endDate") or item["startDate"])
        title = item["title"]
        if end_day < today or re.match(r"^(?:closed\b|open \d|special hours\b)", title, re.I):
            continue
        start, end = day, end_day
        if not item.get("allday") and not item.get("dateonly"):
            start = datetime.combine(day, time(item["startHour"], item["startMinutes"]))
            end = None if item.get("startonly") else datetime.combine(end_day, time(item["endHour"], item["endMinutes"]))
        description = item.get("description") or ""
        hints = " ".join(category_names.get(option, "") for values in (item.get("categories") or {}).values()
                         for option in values)
        ticket = next((button["url"] for button in item.get("buttons", []) if web_link(button.get("url"))), "")
        entries.append(record(source, item["id"], source.url, title, start, end=end, description=description,
                              hints=hints, ticket=ticket, price=visible_price(description)))
        through = max(through, day)
    return Snapshot(tuple(entries), through)


def salem_community(source, today):
    doc = html(source.url)
    cards = doc.select("article.event-card")
    if not cards:
        raise ValueError("Salem Community is missing its events calendar")
    feeds = [replace(source, url=link(card, ".event-title a[href]", source.url),
                     feed=link(card, 'a[download][href$="/calendar.ics"]', source.url),
                     venue=Venue(name=text(card, ".venue-link")))
             for card in cards if card.select_one('.category-link[href="/categories/music"]')]
    host = urlsplit(source.url).hostname
    if len(feeds) > 160 or any(urlsplit(event.feed).hostname != host or urlsplit(event.url).hostname != host
                               for event in feeds):
        raise ValueError("Salem Community event is missing its calendar link")
    with ThreadPoolExecutor(max_workers=4) as pool:
        snapshots = pool.map(lambda event: ical(event, today), feeds)
        entries = tuple(replace(entry, description="") for snapshot in snapshots for entry in snapshot.listings)
    through = max((date.fromisoformat(entry.start_date) for entry in entries), default=today)
    return Snapshot(entries, through)


def weekender_dining(source, today):
    directory = html(source.url)
    venues = {urljoin(source.url, a["href"]).rstrip("/") for a in directory.select("a.venue-row-name[href]")}
    if not venues:
        raise ValueError("Weekender dining directory is missing its venue list")
    issue = html(source.feed)
    cards = {card["id"]: card for card in issue.select(".event[id][data-tag]")}
    events = list(schema_events(issue))
    if not cards or not events:
        raise ValueError("Weekender issue is missing its event data")
    entries = {}
    through = max(date.fromisoformat(local_parts(item["startDate"])[0]) for item in events)
    for item in events:
        location = item.get("location") or {}
        if not isinstance(location, dict):
            continue
        configured_venue = source.venues.get(words(plain(location.get("name"))))
        if not configured_venue and (location.get("url") or "").rstrip("/") not in venues:
            continue
        card = cards.get(urlsplit(item.get("url") or "").fragment)
        if card is None or card["data-tag"] == "sports":
            continue
        category = {"music": "Music", "comedy": "Comedy", "arts": "Arts & culture", "theater": "Theater"}
        default = category.get(card["data-tag"], source.category)
        # The issue marks unpriced listings as $0 in its structured data.
        offers = item.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0]
        if offers.get("price") in (0, "0", "0.00") and item.get("isAccessibleForFree") is not True:
            offers = {}
        if (offers.get("url") or "").rstrip("/") == source.feed.rstrip("/"):
            offers = {key: value for key, value in offers.items() if key != "url"}
        event = dict(item, offers=offers, description=text(card, ".event-note"))
        listing_source = replace(source, category=default, venue=configured_venue or source.venue)
        if listing := schema_listing(listing_source, event, source.feed):
            key = f"{listing.url}#{listing.start_date}T{listing.start_time}|{listing.title}"
            entries[key] = replace(listing, key=key)
    return Snapshot(tuple(entries.values()), through)


ADAPTERS = {**html_feeds.ADAPTERS, **seasonal_feeds.ADAPTERS, "tribe": tribe, "tribe-list": tribe_list, "assabet": assabet, "bibliocommons": bibliocommons,
            "kane-forest": kane_forest, "library-calendar": structured_details, "ical": ical, "libcal": ical,
            "communico": ical, "civicplus": ical, "mapped-ical": ical, "meetup": meetup,
            "taffeta": taffeta, "the-cut": the_cut, "rhp": rhp,
            "structured-details": structured_details, "wix-events": structured_details, "schema-index": structured_details,
            "bandzoogle": structured_details, "eventbrite-organizer": eventbrite_organizer,
            "national-park": national_park,
            "public-campus": public_campus,
            "school-concert": school_concert, "nh-first-day-hikes": nh_first_day_hikes,
            "events-manager": events_manager, "rocketfusion": rocketfusion, "booklovers-gourmet": booklovers_gourmet,
            "burren": burren, "capitol-center": capitol_center, "dewey-hall": dewey_hall, "nesfa": nesfa,
            "discovery-museum": discovery_museum, "great-american-beer-hall": great_american_beer_hall,
            "spothopper": spothopper, "modern-events-calendar": modern_events_calendar,
            "squarespace-events": squarespace_events, "axs-events": axs_events, "musicidb": musicidb,
            "planevently": planevently, "eventscalendar": eventscalendar, "salem-community": salem_community,
            "weekender-dining": weekender_dining, "shopify-workshops": shopify_workshops,
            "structured-class-list": structured_class_list, "dated-schedule": dated_schedule,
            "relentless-dragon": relentless_dragon, "makeit-labs": makeit_labs, "fooevents": fooevents,
            "essex-art-center": essex_art_center, "third-space-kitchen": third_space_kitchen,
            "ical-series": ical_series, "wild-apricot": wild_apricot,
            "arux-programs": arux_programs, "bookthatapp": bookthatapp, "occasion-sessions": occasion_sessions, "daxko": daxko,
            "fareharbor": fareharbor, "placefull-calendar": placefull_calendar,
            "rain-classes": rain_classes, "recdesk-programs": recdesk_programs,
            "trumba": ical, "batavia-fine-arts": batavia_fine_arts, "paramount-calendar": paramount_calendar,
            "arts-people": arts_people, "on-the-stage": on_the_stage, "eventon-theater": eventon_theater,
            "lyric-stage": lyric_stage, "american-repertory": american_repertory,
            "north-shore-music-theatre": north_shore_music_theatre, "umbrella-stage": umbrella_stage}


def verified_details(source, listing):
    if source.adapter in ("meetup", "tribe", "structured-class-list") and source.venues:
        v = listing.venue
        if v.name and v.street and v.town:
            location = words(f"{v.name} | {v.street} | {v.town} | {v.state}")
            if venue := source.venues.get(location):
                listing = replace(listing, venue=venue)
    # A detail can fill a gap only on the exact performance still in the feed.
    detail = source.details.get(listing.key)
    if not detail or not detail.matches(listing):
        return listing
    if (source.id == "ma-artforthesoulgallery-westcomm" and listing.price_text
            and detail.price == listing.price_text + " including ticket fee"):
        listing = replace(listing, price_text=detail.price)
    if detail.price and not listing.price_text:
        kind, label, low, high = price_fields(detail.price)
        listing = replace(listing, price_kind=kind, price_text=label, price_min=low, price_max=high)
    return replace(listing, ticket_url=listing.ticket_url or detail.ticket,
                   description=listing.description or detail.description)


def fetch(source, today, *, detail_urls=()):
    if source.adapter not in ADAPTERS:
        raise ValueError(f"Unknown adapter: {source.adapter}")
    if detail_urls:
        if source.adapter != "schema-index":
            raise ValueError("Supplemental detail pages require a schema-index source")
        host = urlsplit(source.url).hostname
        if any(not web_link(url) or urlsplit(url).hostname != host for url in detail_urls):
            raise ValueError("Every supplemental detail URL must be on the registered source's domain")
    snapshot = ADAPTERS[source.adapter](source, today)
    if source.details or source.venues:
        snapshot = replace(snapshot, listings=tuple(verified_details(source, row) for row in snapshot.listings))
    if source.closures:
        titles = {title.casefold() for title in source.closures}
        closed = [listing for listing in snapshot.listings if not listing.start_time and listing.title.casefold() in titles]
        snapshot = replace(snapshot, listings=tuple(
            listing for listing in snapshot.listings
            if not any(day.start_date <= listing.start_date <= (day.end_date or day.start_date) for day in closed)
        ))
    if accepts := source_listing_filter(source):
        snapshot = replace(snapshot, listings=tuple(
            e for e in snapshot.listings if accepts(e.title, e.url, e.start_date, e)
        ))
    listings = {listing.key: listing for listing in snapshot.listings}
    if len(listings) != len(snapshot.listings):
        raise ValueError("Source returned duplicate listing keys")
    if detail_urls:
        for url in dict.fromkeys(detail_urls):
            for listing in structured_listings(source, url, html(url)):
                if not source.public_programs or accepts(listing.title, listing.url, listing.start_date, listing):
                    listings[listing.key] = listing
    return replace(snapshot, listings=tuple(listings.values()))
