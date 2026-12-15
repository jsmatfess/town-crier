"""Boundary cases for public calendars and winter programs."""

from dataclasses import replace
from datetime import date
from unittest import TestCase
from unittest.mock import patch

from calendar_scrapers.feeds import fetch
from calendar_scrapers.model import Source, Venue


class PublishedSchedules(TestCase):
    venue = Venue("Community Hall", "1 Main Street", "Lowell")
    today = date(2026, 12, 14)

    def collect(self, adapter, markup, *, key="example", titles=(), **options):
        source = Source(key, "Example", "https://example.org/", adapter, venue=self.venue,
                        include_titles=titles, **options)
        with patch("calendar_scrapers.feed_common.get", return_value=markup.encode()):
            return fetch(source, self.today).listings

    def test_market_crosses_year_and_skips_closed_sunday(self):
        page = "98 Hayden Rowe St every Sunday 10am-2pm from December 20 through January 3. There will be no market on December 27."
        opts = dict(key="ma-hopkintonwintermarket-nature", titles=("Market",))
        rows = self.collect("winter-market", page, **opts)
        self.assertEqual([(r.start_date, r.end_time) for r in rows],
                         [("2026-12-20", "14:00"), ("2027-01-03", "14:00")])
        with self.assertRaises(ValueError):
            self.collect("winter-market", page.replace("January 3", "January 4"), **opts)

    def test_market_explicit_dates_win_over_generic_cadence(self):
        page = """2026 Indoor Season Second Saturdays of the Month | 9AM - 1PM
        November 14, December 5, January 9 The Common Room, Zion Lutheran Church 74 First Street"""
        rows = self.collect("winter-market", page, key="ma-pittsfieldwinter-westcomm", titles=("Market",))
        self.assertEqual([r.start_date for r in rows], ["2026-11-14", "2026-12-05", "2027-01-09"])

    def test_marketspread_checks_each_location(self):
        page = """<script type="application/ld+json">{
          "address":{"streetAddress":"1 Main St","addressLocality":"Lowell","addressRegion":"MA"},
          "event":[{"location":{"address":{"streetAddress":"1 Main Street","addressLocality":"Lowell","addressRegion":"MA"}},
          "eventAttendanceMode":"https://schema.org/OfflineEventAttendanceMode",
          "eventStatus":"https://schema.org/EventCancelled","name":"Market",
          "startDate":"2026-12-19T09:00:00-05:00","endDate":"2026-12-19T13:00:00-05:00"}]}</script>"""
        row, = self.collect("marketspread", page, feed="https://example.org/market/")
        self.assertEqual(row.status, "cancelled")
        with self.assertRaises(ValueError):
            self.collect("marketspread", page.replace("1 Main Street", "2 Main Street"), feed="https://example.org/market/")

    def test_holiday_hours_and_fee_change(self):
        page = """Dates Thursday, December 24, 2026 through Monday, December 28, 2026
        Closed Monday, November 30 and Tuesday, December 1, 2026 Rates
        General Admission $30 per car plus $2 ticket fee December 24, 2026 - December 27, 2026
        After Christmas Sales $20 per car plus $2 ticket fee December 28, 2026 - December 28, 2026
        Holidays include Thanksgiving Christmas Eve Christmas Day New Year's Eve New Year's Day
        BUY TICKETS HOURS Monday 5:00 pm - 9:00 pm Saturday 5:00 pm - 10:00 pm Sunday 5:00 pm - 9:00 pm
        Holidays* 5:00 pm - 10:00 pm
        <a href="https://brightnights.ticketspice.com/bright-nights-at-forest-park-2026">Tickets</a>"""
        rows = self.collect("bright-nights", page)
        self.assertEqual([r.end_time for r in rows], ["22:00", "22:00", "22:00", "21:00", "21:00"])
        self.assertEqual([r.price_text for r in rows[-2:]], ["$32 per car including fee", "$22 per car including fee"])
        with self.assertRaises(ValueError):
            self.collect("bright-nights", page.replace("Closed Monday", "Also closed Wednesday. Closed Monday"))

    def test_school_break_and_regular_sessions(self):
        page = """Santa’s Trains at Look Park December 10-13, 17-23, 4 p.m.-8 p.m. daily,
        Christmas Eve 9 a.m.- 12 p.m. The Garden House low sensory Holiday experience, please join us
        on the 22nd from 3 pm-4 pm or the morning of the 24th from 9am till noon"""
        rows = self.collect("look-park", page)
        self.assertEqual(sorted(r.start_time for r in rows if r.start_date == "2026-12-22"), ["15:00", "16:00"])
        self.assertEqual([r.start_time for r in rows if r.start_date == "2026-12-24"], ["09:00"])

    def test_newsletter_weekly_does_not_generate_christmas(self):
        page = "Dec 1, 2026 • 3 min read WEEKLY PROGRAMS LEGO Club Fridays | 3:30–4:45 PM"
        rows = self.collect("petersham", page, titles=("LEGO Club",))
        self.assertEqual([r.start_date for r in rows], ["2026-12-04", "2026-12-11", "2026-12-18"])
        with self.assertRaises(ValueError):
            self.collect("petersham", page + " No LEGO on December 18", titles=("LEGO Club",))

    def test_two_admission_options_are_one_dance(self):
        card = "Social Friday, December 18, 2026 • 8:00 PM Silver & Gold Year End Gala 8 PM to midnight "
        page = "859 Hanover Street, Eastside Plaza, Manchester, NH " + card * 2 + "Tickets - Solo ticket: $25 - Couple ticket: $40"
        row, = self.collect("bella-vita", page, titles=("Gala",))
        self.assertEqual((row.end_date, row.end_time, row.price_text), ("2026-12-19", "00:00", "$25"))
        with self.assertRaises(ValueError):
            self.collect("bella-vita", page.replace("8:00 PM", "7:00 PM", 1), titles=("Gala",))

    def test_groton_two_curtains_and_conflicting_machine_start(self):
        page = """<a class="wpem-event-action-url" href="/concerts/chorus"><h2 class="wpem-heading-text">Chorus</h2></a>
        Dec 20 Sun 02:00 PM Chorus Concert Hall 2 shows! 2pm and 7:30 pm performances!
        <script>{"startDate":"2026-12-20 14:00:00"}</script>"""
        rows = self.collect("groton-hill", page, titles=("Chorus",))
        self.assertEqual([r.start_time for r in rows], ["14:00", "19:30"])
        with self.assertRaises(ValueError):
            self.collect("groton-hill", page.replace("14:00:00", "15:00:00"), titles=("Chorus",))

    def test_tba_stays_untimed_when_production_crosses_months(self):
        page = """Play | Salem Playhouse <a href="/play">Play</a>
        Performances : April 23, 24, 30, & May 1, 2027 Time : To Be Announced Location : Bolles Hall at Salem Playhouse"""
        rows = self.collect("salem-playhouse", page, titles=("Play",))
        self.assertEqual([r.start_date for r in rows], ["2027-04-23", "2027-04-24", "2027-04-30", "2027-05-01"])
        self.assertFalse(any(r.start_time for r in rows))

    def test_matinee_is_not_assigned_the_evening_start(self):
        page = """Theatre Ⅲ - Play Search this site <a href="/upcoming/play">Play</a>
        Saturday, January 30; Friday, February 5; & Saturday, February 6, 2027 at 7:30 p.m.
        Sunday, January 31 & Sunday, February 7, 2027 at 2 p.m."""
        rows = self.collect("theatre-three", page, titles=("Play",))
        self.assertEqual([r.start_time for r in rows], ["19:30"] * 3 + ["14:00"] * 2)

    def test_arlington_performance_weekday(self):
        page = "The Tempest Friday, March 5, 2027, at 8 pm Saturday, March 6, 2027, at 2 pm (special matinee) BUY TICKETS"
        rows = self.collect("arlington-drama", page, titles=("The Tempest",))
        self.assertEqual([r.start_time for r in rows], ["20:00", "14:00"])
        with self.assertRaises(ValueError):
            self.collect("arlington-drama", page.replace("Friday", "Sunday"), titles=("The Tempest",))

    def test_localhub_requires_physical_room(self):
        card = """<div class="card-body"><a href="/calendar/event/1">Knit<span>(Opens in a new tab)</span></a>
        Monday, January 4th 10:30 am - 11:15 am In Person Adult Meeting Room More Details</div>"""
        row, = self.collect("localhub", card + card.replace("In Person", "Virtual") + card.replace("Meeting Room", "Loft"),
                            venues={"meeting room": self.venue})
        self.assertEqual((row.title, row.start_date), ("Knit", "2027-01-04"))

    def test_grange_requires_matching_time_and_address(self):
        page = """<li class="event d20261218 t200000"><span class="title confirmed">Dance</span>
        <div class="location">Guiding Star Grange, 401 Chapman St, Greenfield MA</div>
        <div class="time_in_hover_block">8:00 pm – 10:30 pm</div></li>"""
        row, = self.collect("grange", page)
        self.assertEqual(row.end_time, "22:30")
        for changed in (page.replace("t200000", "t210000"), page.replace("401", "402")):
            with self.assertRaises(ValueError):
                self.collect("grange", changed)

    def test_civic_card_must_agree_with_postal_address_and_start(self):
        page = """<li><a id="eventTitle_1" href="/?EID=1">Council</a><div class="date">December 15, 2026, 2:00 PM</div>
        <span itemprop="startDate">2026-12-15T14:00:00</span><span itemprop="streetAddress">1 Main St</span>
        <span itemprop="addressLocality">Lowell</span></li>"""
        row, = self.collect("civic-cards", page, venues={"hall": self.venue})
        self.assertEqual(row.start_time, "14:00")
        for changed in (page.replace("14:00", "15:00"), page.replace("1 Main", "2 Main")):
            with self.assertRaises(ValueError):
                self.collect("civic-cards", changed, venues={"hall": self.venue})

    def test_westfield_ignores_extra_meetup_wednesdays(self):
        from calendar_scrapers.feed_common import Snapshot
        from calendar_scrapers.model import Listing
        title = "Game Night - Westfield - 1st & 3rd Wednesday of the Month"
        source = Source("ma-westfield-ma-card-and-board-game-club-westcomm", "Games",
                        "https://www.meetup.com/games/events/", "meetup", venue=self.venue)
        row = Listing("1", title, source.url + "123/", "2026-12-16", self.venue, start_time="18:00")
        rows = [replace(row, start_date=f"2026-12-{d}") for d in ("09", "16", "23", "30")]
        with patch("calendar_scrapers.feeds.ical", return_value=Snapshot(tuple(rows))), \
             patch("calendar_scrapers.feeds.html"), \
             patch("calendar_scrapers.feeds.schema_events", return_value=[{"startDate": "2026-12-16T18:00"}]), \
             patch("calendar_scrapers.feeds.schema_listing", return_value=row):
            result, = fetch(source, self.today).listings
        self.assertEqual(result.start_date, "2026-12-16")

    def tribe(self, key, title, dates, *, description="", cost="", address="1 Main Street",
              town="Lowell", name="Community Hall", **options):
        source = Source(key, "Example", "https://example.org/", "tribe", venue=self.venue, **options)
        items = [{"id": i, "title": title, "description": description, "cost": cost,
                  "url": f"https://example.org/{i}", "start_date": start, "end_date": end,
                  "venue": {"venue": name, "address": address, "city": town, "state": "MA"}}
                 for i, (start, end) in enumerate(dates)]
        with patch("calendar_scrapers.feeds.get_json", return_value={"events": items}):
            return fetch(source, self.today).listings

    def test_support_group_filters_placeholders_and_unverified_centers(self):
        dates = [("2026-12-30 08:00:00", "2026-12-30 17:00:00"), ("2026-12-30 19:00:00", "2026-12-30 20:30:00")]
        opts = dict(venues={"community hall": self.venue})
        row, = self.tribe("ma-learn2cope-community", "Lowell", dates, **opts)
        self.assertEqual((row.start_time, row.title), ("19:00", "Learn to Cope Family Support Meeting · Lowell"))
        self.assertFalse(self.tribe("ma-learn2cope-community", "Lowell", dates, address="2 Main St", **opts))
        self.assertFalse(self.tribe("ma-learn2cope-community", "Other", dates, **opts))

    def test_chp_excludes_holiday_repeats_and_other_buildings(self):
        dates = [(f"2026-12-{d} 10:00:00", f"2026-12-{d} 11:00:00") for d in ("17", "24", "31")]
        row, = self.tribe("ma-chpberkshires-westcomm", "TODDLER PLAY", dates,
                          exclude_on={day: ("TODDLER PLAY",) for day in ("2026-12-24", "2026-12-31")})
        self.assertEqual(row.start_date, "2026-12-17")
        self.assertFalse(self.tribe("ma-chpberkshires-westcomm", "TODDLER PLAY", dates, address="2 Main St"))

    def test_conway_confirms_street_in_name_field(self):
        dates = [(f"2026-12-{d} 09:15:00", f"2026-12-{d} 10:15:00") for d in ("19", "20")]
        row, = self.tribe("ma-uccofconway-westcomm", "Services", dates, name="1 Main St", address="")
        self.assertEqual((row.start_date, row.venue), ("2026-12-20", self.venue))
        self.assertFalse(self.tribe("ma-uccofconway-westcomm", "Services", dates, name="2 Main St", address=""))

    def test_suggested_donation_needs_publisher_wording(self):
        dates = [("2026-12-20 14:30:00", "2026-12-20 15:30:00")]
        opts = dict(cost="$20", include_titles=("Tai Chi",))
        row, = self.tribe("ma-edithwharton-westcomm", "Tai Chi", dates,
                          description="A suggested donation of $20/per person.", **opts)
        self.assertEqual(row.price_text, "$20 suggested donation")
        with self.assertRaises(ValueError):
            self.tribe("ma-edithwharton-westcomm", "Tai Chi", dates, description="Tickets required", **opts)

    def test_gallery_fee_note_never_overrides_changed_total(self):
        from datetime import datetime
        from calendar_scrapers.feeds import verified_details
        from calendar_scrapers.model import Listing, ListingDetails
        detail = ListingDetails("Class", datetime(2027, 1, 9, 13), price="$15.38 including ticket fee")
        source = Source("ma-artforthesoulgallery-westcomm", "Gallery", "https://example.org/",
                        "wix-events", details={"key": detail})
        row = Listing("key", "Class", source.url, "2027-01-09", self.venue, start_time="13:00", price_text="$15.38")
        self.assertEqual(verified_details(source, row).price_text, detail.price)
        self.assertEqual(verified_details(source, replace(row, price_text="$18")).price_text, "$18")

    def test_unh_home_opponent_and_season_rollover(self):
        page = """<title>2026-27 Men's Ice Hockey Schedule</title>
        <div class="s-game-card"><span class="s-stamp__text">vs</span>
        <div class="s-game-card__header__team-event-info">RIT Community Hall Durham, N.H.</div>
        <div class="s-game-card__header__game-score-time">Jan 2 (Sat) 7 PM</div></div>"""
        row, = self.collect("unh-home-games", page + page.replace(">vs<", ">at<") + page.replace("7 PM", "TBA"),
                            venues={"hall": self.venue})
        self.assertEqual((row.title, row.start_date, row.start_time), ("UNH Men’s Hockey vs. RIT", "2027-01-02", "19:00"))
        with self.assertRaises(ValueError):
            self.collect("unh-home-games", page.replace("(Sat)", "(Sun)"), venues={"hall": self.venue})

    def test_campus_detail_requires_same_publisher_and_confirmed_room(self):
        page = """<script type="application/ld+json">[{"@type":"Event","name":"Chess",
        "location":{"name":"Museum"},"startDate":"2027-01-09T11:00:00-05:00","endDate":"2027-01-09",
        "eventStatus":"https://schema.org/EventScheduled"}]</script>"""
        fields = dict(event_pages=("https://example.org/detail",), venues={"chess museum": self.venue})
        row, = self.collect("campus-pages", page, **fields)
        self.assertEqual((row.start_time, row.end_time), ("11:00", ""))
        with self.assertRaises(ValueError):
            self.collect("campus-pages", page.replace("Museum", "Elsewhere"), **fields)
        with self.assertRaises(ValueError):
            self.collect("campus-pages", page, event_pages=("https://other.example/detail",))

    def test_park_check_in_is_not_the_finish(self):
        page = """On January 1, 2027, enjoy a self-guided hike
        <section class="generic-text"><a href="/park">Example State Park</a>
        Address: 1 Main St, Lowell, NH 00000 Check-In 12:00pm to 2:00pm Event begins at 12:00pm and ends at 3:00pm
        <a href="/unknown">Other State Park</a>Event begins at 10:00am and ends at 11:00am</section>"""
        options = dict(venues={"example state park": replace(self.venue, name="Example State Park")})
        row, = self.collect("nh-first-day", page, **options)
        self.assertEqual((row.start_time, row.end_time), ("12:00", "15:00"))
        with self.assertRaises(ValueError):
            self.collect("nh-first-day", page.replace("1 Main", "3 Main"), **options)

    def test_armory_checks_both_printed_times(self):
        page = """West Mass Brass Annual Holiday Concert Springfield Armory National Historic Site
        Dec 19, 2026 at 1:00 PM Free Join us on Saturday, December 19 from 1:00pm-2:30pm, performed by West Mass Brass"""
        opts = dict(feed="https://example.org/concert", venues={"museum": self.venue})
        row, = self.collect("armory-concert", page, **opts)
        self.assertEqual((row.end_time, row.price_text), ("14:30", "Free"))
        with self.assertRaises(ValueError):
            self.collect("armory-concert", page.replace("1:00 PM", "2:00 PM"), **opts)
