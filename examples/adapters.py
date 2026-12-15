"""Explore individual adapters offline with python -m examples.adapters [names]."""

import argparse

from . import calendars, structured, tricky_calendars, venues

EXAMPLES = {
    "assabet": structured.assabet,
    "axs-events": venues.axs_events,
    "bandzoogle": structured.bandzoogle,
    "burren": venues.burren,
    "capitol-center": venues.capitol_center,
    "civicplus": calendars.civicplus,
    "communico": calendars.communico,
    "dated-schedule": calendars.dated_schedule,
    "dewey-hall": venues.dewey_hall,
    "eventbrite-organizer": structured.eventbrite_organizer,
    "great-american-beer-hall": venues.great_american_beer_hall,
    "groton-hill": tricky_calendars.concert,
    "ical": calendars.ical,
    "libcal": calendars.libcal,
    "library-calendar": structured.library_calendar,
    "mapped-ical": calendars.mapped_ical,
    "mec-library": venues.mec_library,
    "meetup": calendars.meetup,
    "modern-events-calendar": venues.modern_events_calendar,
    "musicidb": venues.musicidb,
    "north-shore-music-theatre": venues.north_shore_music_theatre,
    "on-the-stage": venues.on_the_stage,
    "public-campus": calendars.public_campus,
    "rhp": venues.rhp,
    "salem-community": calendars.salem_community,
    "schema-index": structured.schema_index,
    "school-concert": calendars.school_concert,
    "spothopper": venues.spothopper,
    "squarespace-events": venues.squarespace_events,
    "structured-class-list": structured.structured_class_list,
    "structured-details": structured.structured_details,
    "taffeta": venues.taffeta,
    "the-cut": venues.the_cut,
    "tribe": structured.tribe,
    "tribe-list": structured.tribe_list,
    "unh-home-games": calendars.unh_home_games,
    "winter-market": tricky_calendars.winter_market,
    "wix-events": structured.wix_events,
}


def describe(event):
    when = f"{event.start_date} {event.start_time or 'TBA'}"
    if event.end_time:
        day = f"{event.end_date} " if event.end_date != event.start_date else ""
        when += f" – {day}{event.end_time}"
    details = [when, event.title, event.venue.name]
    if event.doors:
        details.append(f"doors {event.doors}")
    details.extend([event.price_text, event.age, event.status])
    return "  " + " | ".join(filter(None, details))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("names", nargs="*", help="adapter names (default: all)")
    parser.add_argument("--list", action="store_true", help="describe the examples without running them")
    args = parser.parse_args()
    for name in args.names:
        if name not in EXAMPLES:
            parser.error(f"Unknown example {name!r}. Use --list to see the available adapters.")
    for name in args.names or EXAMPLES:
        example = EXAMPLES[name]
        print(f"{name} — {example.__doc__}")
        if args.list:
            continue
        for event in example().listings:
            print(describe(event))
            print(f"    {event.url}")
            if event.ticket_url and event.ticket_url != event.url:
                print(f"    Tickets  {event.ticket_url}")
        print()


if __name__ == "__main__":
    main()
