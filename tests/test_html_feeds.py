"""Exercise publisher HTML through the calendar collector."""

import unittest
from datetime import date
from unittest.mock import patch

from calendar_scrapers.feeds import fetch
from calendar_scrapers.model import Source, Venue


class HtmlCalendars(unittest.TestCase):
    today = date(2026, 12, 14)
    venue = Venue("Library", "1 Main Street", "Lowell")

    def collect(self, adapter, markup, **fields):
        source = Source("example", "Example", "https://example.org/events/", adapter, venue=self.venue, **fields)
        with patch("calendar_scrapers.feed_common.get", return_value=markup.encode()):
            return fetch(source, self.today).listings

    def test_notices_require_a_verified_room_and_keep_start_only_times(self):
        card = """<div class="type-event"><h3 class="entry-title"><a href="/event/board">Board</a></h3>
        <div class="date-box">Dec <span>15</span> 2026</div><time class="start-time">6:30pm</time>
        <span class="location">Library</span></div>"""
        row, = self.collect("town-notices", card + card.replace("Library", "Town Hall"),
                            venues={"library": self.venue})
        self.assertEqual((row.url, row.start_date, row.start_time, row.end_time),
                         ("https://example.org/event/board", "2026-12-15", "18:30", ""))

    def test_town_grid_reads_location_time_and_day_from_the_same_cell(self):
        markup = """<title>December 2026 Calendar - Town</title><table id="calendar"><tr>
        <td><span class="calendarDateNumber">16</span><div class="calendarItem"
        data-title="&lt;span class='cal-time'&gt;6:00 p - 8:00 p&lt;/span&gt;
        &lt;span class='cal-title'&gt;&lt;a href='/d/1'&gt;Knit&lt;/a&gt; CANCELLED&lt;/span&gt;
        &lt;span class='cal-description'&gt;GML&lt;/span&gt;"></div></td></tr></table>"""
        row, = self.collect("town-grid", markup, venues={"gml": self.venue})
        self.assertEqual((row.start_date, row.start_time, row.end_time, row.status),
                         ("2026-12-16", "18:00", "20:00", "cancelled"))

    def test_engaged_patrons_handles_new_year_and_rejects_wrong_weekday(self):
        card = """<div class="LEEventWrapper"><div class="LETitle"><a href="event">Tea</a></div>
        <div class="LEDate">Saturday, Jan. 2, 10-12pm</div></div>"""
        row, = self.collect("engaged-patrons", card)
        self.assertEqual((row.start_date, row.start_time, row.end_time), ("2027-01-02", "10:00", "12:00"))
        with self.assertRaises(ValueError):
            self.collect("engaged-patrons", card.replace("Saturday", "Sunday"))

    def test_assabet_uses_the_venue_on_each_card(self):
        card = """<div class="listing-event event"><h3><a href="knit">Knit</a></h3>
        <span class="event-day">Monday, December 14</span><span class="event-time">1:00—2:30 PM</span>
        <span class="event-location-branch">Library</span><span class="event-location-location">Loft</span>
        <span class="event-location-address">1 Main Street, Lowell, MA, 01852</span></div>"""
        row, = self.collect("assabet-list", card + card.replace("1 Main Street", "2 Main Street"))
        self.assertEqual((row.venue.name, row.end_time), ("Library · Loft", "14:30"))

    def test_mec_joins_only_the_linked_tooltip(self):
        card = """<div data-mec-cell="20261215"><a class="mec-monthly-tooltip" href="/knit"
        data-tooltip-content="#knit"><span class="mec-event-title">Knit</span></a>
        <div id="wrong"><span class="mec-tooltip-event-time">7 pm</span></div>
        <div id="knit"><span class="mec-tooltip-event-time">3 pm - 4 pm</span></div></div>"""
        row, = self.collect("mec-library", card)
        self.assertEqual(row.start_time, "15:00")
        with self.assertRaises(ValueError):
            self.collect("mec-library", card.replace("#knit", "#missing"))

    def test_simple_calendar_checks_town_hall_and_weekday(self):
        card = """<li class="simcal-event"><span class="simcal-event-title">Balance Class</span>
        <span itemprop="startDate" content="2026-12-15T11:30:00-05:00"></span>
        <span itemprop="endDate" content="2026-12-15T12:30:00-05:00"></span>
        <span itemprop="location">Hancock Town Hall</span></li>"""
        row, = self.collect("simple-calendar", card + card.replace("12-15", "12-18"),
                            venues={"hancock town hall": self.venue})
        self.assertEqual(row.start_date, "2026-12-15")

    def test_school_year_and_weekday(self):
        markup = """Ages: 7 to 12 Time: 2-4pm Tuition: $70 per day
        <h3>2026-2027 Half Day Wednesday Workshop Dates:</h3>
        <div class="s3_row"><p>September 16<br>January 6</p></div>"""
        rows = self.collect("acton-art", markup)
        self.assertEqual(rows[-1].start_date, "2027-01-06")
        with self.assertRaises(ValueError):
            self.collect("acton-art", markup.replace("January 6", "January 7"))

    def test_guthrie_stops_on_an_exception(self):
        markup = """<p>Praise Sunday: A service held on the first Sunday of each month from
        11:00 AM to noon. All are welcome to attend. Free Community Lunch: Held every Wednesday
        from 12PM to 1PM. Musical Instrument Lending Library:</p>"""
        rows = self.collect("guthrie-programs", markup)
        self.assertEqual([(r.title, r.start_date, r.start_time, r.end_time, r.price_kind) for r in rows if r.title == "Community Lunch"],
                         [("Community Lunch", day, "12:00", "13:00", "free")
                          for day in ("2026-12-16", "2026-12-23", "2026-12-30", "2027-01-06")])
        service, = [r for r in rows if r.title != "Community Lunch"]
        self.assertEqual((service.title, service.start_date, service.start_time, service.end_time),
                         ("Praise Sunday", "2027-01-03", "11:00", "12:00"))
        with self.assertRaises(ValueError):
            self.collect("guthrie-programs", markup.replace("1PM.", "1PM. Except December 23."))

    def test_carle_requires_confirmed_admission(self):
        markup = """<article class="node--type-event"><div class="event-listing__title">
        <a href="/visit/programs-events/carle-after-dark-art">The Carle After Dark: Art</a></div></article>
        <main><h1 class="page-title">The Carle After Dark: Art</h1>Pay as you wish!
        <div class="field--name-field-date"><time datetime="2027-01-07T16:00:00-05:00"></time>
        <time datetime="2027-01-07T20:00:00-05:00"></time></div></main>"""
        row, = self.collect("carle-after-dark", markup)
        self.assertEqual(row.end_time, "20:00")
        with self.assertRaises(ValueError):
            self.collect("carle-after-dark", markup.replace("Pay as you wish!", "Members only"))

    def test_squarespace_published_starts_inside_a_calendar_block(self):
        def rows(key, title, label):
            source = Source(key, "Example", "https://example.org/", "squarespace-events", venue=self.venue)
            markup = f"""<div class="eventlist"><article class="eventlist-event">
            <h3 class="eventlist-title"><a href="/event">{title}</a></h3>
            <a class="eventlist-meta-export-google" href="?dates=20261224T210000Z/20261225T030000Z"></a>
            <div class="eventlist-description">{label}</div></article></div>"""
            with patch("calendar_scrapers.feed_common.get", return_value=markup.encode()):
                return fetch(source, self.today)
        bingo, = rows("ma-kofcwhitmancom-map", "Monday Night Bingo",
                      "Doors open early at 4 PM. The matinee game starts at 6 PM").listings
        self.assertEqual((bingo.doors, bingo.start_time), ("16:00", "18:00"))
        services = rows("ma-quaboagchurchorg-map", "Christmas Eve", "Service Times: 4:00 PM & 6:00 PM")
        self.assertEqual([r.start_time for r in services.listings], ["16:00", "18:00"])
        self.assertEqual(services.withdrawn_keys, ())
        market, = rows("ma-quaboagchurchorg-map", "Homemade with LOVE Market", "Community swap").listings
        self.assertEqual((market.title, market.start_time), ("Homemade with LOVE Market", "16:00"))
        with self.assertRaises(ValueError):
            rows("ma-quaboagchurchorg-map", "Christmas Eve", "Service Times: TBA")
        with self.assertRaises(ValueError):
            rows("ma-kofcwhitmancom-map", "Monday Night Bingo", "Doors open early at 4 PM")

    def test_mec_inline_cards_keep_occurrences_on_separate_days(self):
        card = """<div data-mec-cell="20261215"><article class="mec-event-article">
        <h3 class="mec-event-title"><a href="/knit">Knitting Club</a></h3>
        <div class="mec-event-time">5:00 pm - 7:00 pm</div></article></div>"""
        rows = self.collect("mec-library", card + card + card.replace("1215", "1222"))
        self.assertEqual([r.start_date for r in rows], ["2026-12-15", "2026-12-22"])
        with self.assertRaises(ValueError):
            self.collect("mec-library", card + card.replace("7:00 pm", "8:00 pm"))

    def test_buckland_uses_full_registration_notes_and_omits_unconfirmed_room(self):
        card = """<li class="simcal-event"><span class="simcal-event-title">Coil Basket Making Workshop *Register*</span>
        <span itemprop="startDate" content="2026-12-15T14:00:00-05:00"></span>
        <span itemprop="endDate" content="2026-12-15T16:00:00-05:00"></span>
        <span class="simcal-event-description">Register by phone</span></li>"""
        row, = self.collect("simple-calendar", card + card.replace("by phone", "…"),
                            venues={"buckland public library": self.venue})
        self.assertEqual(row.description, "Register by phone")
        with self.assertRaises(ValueError):
            self.collect("simple-calendar", card.replace("Coil Basket Making", "Beaded Snowflake"),
                         venues={"buckland public library community room": self.venue})
