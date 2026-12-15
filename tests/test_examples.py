"""Keep the runnable walkthrough in sync with the adapters."""

import io
import runpy
from contextlib import redirect_stdout
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

DEMO = Path(__file__).resolve().parents[1] / "examples" / "tricky_calendars.py"


class OfflineExamples(TestCase):
    def test_tricky_calendars(self):
        output = io.StringIO()
        with patch("socket.getaddrinfo", side_effect=AssertionError("Unexpected DNS lookup")), redirect_stdout(output):
            runpy.run_path(str(DEMO), run_name="__main__")
        lines = output.getvalue().splitlines()
        self.assertEqual([line.strip() for line in lines if line.startswith("  20")], [
            "2026-12-20 10:00  Winter Market (scheduled)",
            "2027-01-03 10:00  Winter Market (scheduled)",
            "2026-12-20 14:00  Winter Chorus (scheduled)",
            "2026-12-20 19:30  Winter Chorus (scheduled)",
            "2026-12-18 17:30  Screen Printing (sold out)",
            "2026-12-19 11:00  Clay & Color (scheduled)",
        ])
        self.assertIn("  Stopped for review — Concert times disagree", lines)
        self.assertIn("  Requesting page 2 with categories=workshops", lines)
