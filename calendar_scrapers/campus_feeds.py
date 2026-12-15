"""Public university programs and home games at verified venues."""

import re
from datetime import datetime, timedelta
from urllib.parse import urlencode, urlsplit

from .feed_common import Snapshot, clock_time
from .http import get_json
from .model import local_parts, plain, words
from .workshop_feeds import schedule_entry


def _campus_details(event):
    """Map Localist's published place and room to a reviewed physical site."""
    place = event["location_name"] or ""
    room = (event.get("room_number") or "").strip()
    title = event["title"]
    description = event.get("description_text") or ""
    ticket = ""
    sport = False
    if place in {"Chestnut, Hill, Mass., Conte Forum", "Chestnut Hill, Mass., Conte Forum", "Conte Forum"}:
        # The BC sports feed also lists away games and unticketed team activities.
        match = re.search(r"Tickets:\s*(https://bceagles\.evenue\.net/\S+)", description)
        if not match or not re.match(r"Boston College .+ vs\.? ", title) or room:
            return None
        place, ticket, sport = "Conte Forum", match[1], True
    elif place == "Kendall Sports & Dance Complex" and not room:
        sport = True
        if title.startswith("(Swimming & Diving) ") and "MHC Natatorium" in description:
            place = "Kendall Natatorium"
        elif not (title.startswith("(Women's Basketball) ") and " vs. Mount Holyoke" in title):
            return None
    elif place == "Hampden Gallery":
        # The neighboring thrift shop borrows the gallery's Localist venue.
        if "New2U Thrift Store" not in description or "Southwest Concourse" not in description:
            return None
        place = "New2U Thrift Store"
    return words(f"{place} {room}"), title, ticket, sport


def public_campus(source, today):
    last = today + timedelta(days=source.horizon_days - 1)
    entries = {}
    audience = "event_target_audience" if source.id == "mount-holyoke-public" else "event_audience"
    host = urlsplit(source.url).netloc
    for page in range(1, 21):
        query = urlencode(dict(start=today, end=last, pp=100, page=page))
        data = get_json(source.url + "api/2/events?" + query)
        for item in data["events"]:
            event = item["event"]
            if (event["status"] != "live" or event["publish_status"] != "published"
                    or event["private"] is not False or event["rejected"] or not event["show_in_listings"]
                    or event["experience"] != "inperson"):
                continue
            labels = {a["name"] for a in event["filters"].get(audience, [])}
            if not labels.intersection({"Public", "General Public", "Public/Everyone"}):
                continue
            description = plain(event.get("description_text") or "")
            if re.search(r"\b(?:cancelled|canceled|postponed|invite[- ]only|by invitation only|private event|open only to|"
                         r"(?:students?|faculty|staff|members?|affiliates?)[- ]only|closed to the public|"
                         r"not open to the public|test event|invitation[- ]only|sold out)\b", event["title"] + " " + description, re.I):
                continue
            details = _campus_details(event)
            if not details or details[0] not in source.venues:
                continue
            label, title, ticket, sport = details
            venue = source.venues[label]
            address = event.get("address")
            if address and not words(address).startswith(words(venue.street) + " ") and words(address) != words(venue.street):
                continue
            url = event["localist_url"]
            if urlsplit(url).netloc != host:
                continue
            for occurrence in event["event_instances"]:
                slot = occurrence["event_instance"]
                if slot["all_day"] or slot.get("canceled") or slot.get("cancelled"):
                    continue
                start = slot["start"]
                day, clock = local_parts(start)
                if not clock or not today.isoformat() <= day <= last.isoformat():
                    continue
                # Sports imports have nominal two- or three-hour durations.
                entry = schedule_entry(source, url, title, start, venue=venue, ticket=ticket,
                                       description=description, end=None if sport else slot["end"],
                                       price="Free" if event.get("free") and event.get("ticket_cost") == "Free" else "")
                entries[entry.key] = entry
        if not data["page"]["next_page"]:
            return Snapshot(tuple(entries.values()), last)
    raise ValueError("Incomplete Localist calendar")


def school_concert(source, today):
    last = today + timedelta(days=source.horizon_days - 1)
    entries = []
    for post in get_json(source.feed):
        title = plain(post["title"]["rendered"])
        content = post["content"]
        if post["status"] != "publish" or content["protected"] or not title.startswith("Annual WCS Christmas Concert"):
            continue
        info = plain(content["rendered"])
        if ("Free and open to the public" not in info
                or re.search(r"cancell?ed|postponed|closed to the public|invitation only|sold out", info + title, re.I)):
            continue
        slot = re.search(r"WHEN\s*:\s*(\w+ \d+, \d{4}) TIME\s*:\s*(\d+:\d\d\s*[AP]M) WHERE\s*:\s*"
                         r"Valley Chapel\s*\|\s*14 Hunter Rd\.?\s*\|\s*Uxbridge, MA", info, re.I)
        if not slot:
            raise ValueError("Recheck WCS public concert venue and time")
        day = datetime.strptime(slot[1], "%B %d, %Y").date()
        if today <= day <= last:
            entries.append(schedule_entry(source, post["link"], "Whitinsville Christian School Christmas Concert",
                                          f"{day}T{clock_time(slot[2])}", description=info, price="Free",
                                          venue=source.venues["valley chapel"]))
    return Snapshot(tuple(entries), last)
