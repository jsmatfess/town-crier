"""Exercise the offline catalog through the actual adapter dispatch table."""

import io
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from town_crier import ADAPTERS

# The examples ship in the checkout, outside the installed Python package.
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    from examples.adapters import EXAMPLES, main


class AdapterExamples(TestCase):
    def setUp(self):
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS lookup")))

    def test_every_example_runs_the_named_adapter(self):
        for name, example in EXAMPLES.items():
            with self.subTest(adapter=name):
                with patch.dict(ADAPTERS, {name: Mock(wraps=ADAPTERS[name])}):
                    rows = example().listings
                    ADAPTERS[name].assert_called_once()
                self.assertTrue(rows)
                self.assertTrue(all(r.title and r.start_time and r.venue.name for r in rows))
                self.assertEqual(len({r.key for r in rows}), len(rows))

    def test_series_keeps_tickets_and_availability_separate(self):
        early, late = EXAMPLES["rhp"]().listings
        self.assertEqual((early.doors, early.start_time, early.status), ("17:00", "18:00", "sold out"))
        self.assertEqual((late.doors, late.start_time, late.status), ("20:00", "21:00", "scheduled"))
        self.assertTrue(early.ticket_url.endswith("/ticket/p/6"))
        self.assertTrue(late.ticket_url.endswith("/ticket/p/9"))

    def test_venue_details(self):
        bill, = EXAMPLES["musicidb"]().listings
        self.assertEqual((bill.title, bill.age, bill.price_text), ("Juniper Field / Paper Maps", "21+", "$12"))
        show, = EXAMPLES["the-cut"]().listings
        self.assertEqual((show.price_min, show.price_max), (1500, 2500))
        postponed, = EXAMPLES["axs-events"]().listings
        self.assertEqual(postponed.status, "postponed")
        room, = EXAMPLES["meetup"]().listings
        self.assertEqual((room.venue.name, room.venue.town), ("East Hall", "Salem"))

    def test_overnight_and_repeated_dates(self):
        for adapter in ("squarespace-events", "modern-events-calendar"):
            show, = EXAMPLES[adapter]().listings
            self.assertEqual((show.start_date, show.end_date, show.end_time), ("2026-12-19", "2026-12-20", "01:00"))
        for adapter, dates in (("wix-events", ["2026-12-19", "2026-12-26"]),
                               ("spothopper", ["2026-12-15", "2026-12-29"]),
                               ("tribe-list", ["2026-12-19", "2026-12-20"])):
            self.assertEqual([r.start_date for r in EXAMPLES[adapter]().listings], dates)

    def test_structured_details(self):
        series, = EXAMPLES["eventbrite-organizer"]().listings
        self.assertEqual((series.start_date, series.start_time, series.status), ("2026-12-23", "19:30", "sold out"))
        show, = EXAMPLES["structured-class-list"]().listings
        self.assertEqual((show.end_date, show.status), ("2026-12-19", "sold out"))
        cancelled, = EXAMPLES["assabet"]().listings
        self.assertEqual((cancelled.status, cancelled.end_time), ("cancelled", "15:00"))

    def test_cli_selection(self):
        output = io.StringIO()
        with patch.object(sys, "argv", ["examples.adapters", "rhp", "musicidb"]), redirect_stdout(output):
            main()
        self.assertIn("doors 17:00 | sold out", output.getvalue())
        self.assertIn("Paper Maps", output.getvalue())
        self.assertNotIn("Night Train", output.getvalue())
