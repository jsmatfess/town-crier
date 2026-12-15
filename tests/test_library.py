"""Exercise the standalone API with fixed dates and no publisher traffic."""

from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from calendar_scrapers import ADAPTERS, fetch, http, parse_ical, read_sources

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
TODAY = date(2026, 12, 12)


class PublicAPI(TestCase):
    def setUp(self):
        self.sources = read_sources(EXAMPLES / "sources.toml")

    def test_offline_recurrence_skips_exception_and_includes_horizon(self):
        source = self.sources["library"]
        data = (EXAMPLES / "library.ics").read_bytes()
        snapshot = parse_ical(source, TODAY, data)
        self.assertEqual(snapshot.through, date(2026, 12, 26))
        self.assertEqual([(e.start_date, e.start_time) for e in snapshot.listings],
                         [("2026-12-12", "14:00"), ("2026-12-26", "14:00")])
        with patch("calendar_scrapers.feeds.get", return_value=data) as read:
            self.assertEqual(fetch(source, TODAY), snapshot)
            read.assert_called_once_with(source.feed)

    def test_source_filter_is_explicit(self):
        data = (EXAMPLES / "library.ics").read_bytes().replace(b"Board game afternoon", b"Town Council Meeting")
        source = self.sources["library"]
        with patch("calendar_scrapers.feeds.get", return_value=data):
            self.assertEqual(len(fetch(source, TODAY).listings), 2)
            filtered = replace(source, exclude_titles=("Town Council Meeting",))
            self.assertEqual(fetch(filtered, TODAY).listings, ())

    def test_tribe_pagination_retains_category(self):
        source = self.sources["arts"]
        pages = [{"events": [], "next_rest_url": source.feed + "?page=2"}, {"events": []}]
        with patch("calendar_scrapers.feeds.get_json", side_effect=pages) as read:
            fetch(replace(source, feed=source.feed + "?categories=workshops"), TODAY)
        queries = [parse_qs(urlsplit(call.args[0]).query) for call in read.call_args_list]
        self.assertEqual([query["categories"] for query in queries], [["workshops"], ["workshops"]])
        self.assertEqual(queries[-1]["page"], ["2"])

    def test_unknown_adapter_fails_before_fetching(self):
        self.assertTrue(all(callable(adapter) for adapter in ADAPTERS.values()))
        with self.assertRaisesRegex(ValueError, "Unknown adapter"):
            fetch(replace(self.sources["arts"], adapter="missing"), TODAY)


class PublisherRequests(TestCase):
    def test_backoff_blocks_second_request_to_same_host(self):
        opener = Mock()
        url = "https://busy.example.org/feed"
        opener.open.side_effect = HTTPError(url, 429, "Busy", {"Retry-After": "90"}, None)
        with patch.dict(http._hosts, {}, clear=True):
            with self.assertRaises(HTTPError):
                http.get(url, opener=opener)
            with self.assertRaises(http.PublisherBackoff):
                http.get(url + "/2", opener=opener)
        opener.open.assert_called_once()

    def test_redirect_address_is_checked_before_second_read(self):
        opener = Mock()
        url = "https://calendar.example.org/feed"
        opener.open.side_effect = HTTPError(url, 302, "Moved", {"Location": "file:///tmp/events"}, None)
        with self.assertRaises(ValueError):
            http.get(url, opener=opener)
        opener.open.assert_called_once()

    def test_mixed_private_and_public_addresses_are_rejected(self):
        addresses = [(None, None, None, None, (ip, 443)) for ip in ("1.1.1.1", "127.0.0.1")]
        with patch("socket.getaddrinfo", return_value=addresses), patch("socket.create_connection") as connect:
            with self.assertRaises(ValueError):
                http.connect_public(("calendar.example.org", 443), 5, None)
            connect.assert_not_called()
