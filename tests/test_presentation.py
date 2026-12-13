import unittest
from unittest.mock import patch
from datetime import timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.presentation import pacific_time, paginate_tickets, inventory_page


class PresentationTests(unittest.TestCase):
    def test_pacific_daylight_and_standard_time(self):
        try:
            zone = ZoneInfo("America/Los_Angeles")
        except ZoneInfoNotFoundError:
            self.skipTest("Install tzdata to exercise Pacific timezone")
        with patch("src.presentation.DISPLAY_ZONE", zone):
            self.assertEqual(pacific_time("2026-12-10T01:42:36+00:00"),
                             "Dec 09, 2026 · 05:42:36 PM PST")
            self.assertEqual(pacific_time("2026-07-10T01:42:36Z"),
                             "Jul 09, 2026 · 06:42:36 PM PDT")

    def test_explicit_utc_fallback_and_invalid_values(self):
        with patch("src.presentation.DISPLAY_ZONE", timezone.utc):
            self.assertEqual(pacific_time("2026-12-10T01:42:36+00:00"),
                             "Dec 10, 2026 · 01:42:36 AM UTC")
            self.assertEqual(pacific_time(""), "—")
            self.assertEqual(pacific_time("invalid"), "invalid")

    def test_ticket_pages_boundaries_and_order(self):
        rows = list(range(25, 0, -1))
        for requested, expected, start, end in [("1", rows[:10], 1, 10),
                                                ("2", rows[10:20], 11, 20),
                                                ("3", rows[20:], 21, 25)]:
            with self.subTest(page=requested):
                visible, info = paginate_tickets(rows, requested)
                self.assertEqual(visible, expected)
                self.assertEqual((info["start"], info["end"], info["pages"], info["matching"]),
                                 (start, end, 3, 25))

    def test_ticket_pages_invalid_or_large_requests(self):
        rows = list(range(25))
        for value in ("", "-2", "0", "a", "1.5", "٢", None):
            self.assertEqual(paginate_tickets(rows, value)[1]["page"], 1)
        for value in ("9999", "9" * 5000, "00000000000000003"):
            self.assertEqual(paginate_tickets(rows, value)[1]["page"], 3)
        self.assertEqual(paginate_tickets([], "100"), ([], {
            "page": 1, "pages": 1, "start": 0, "end": 0, "matching": 0, "numbers": [1]}))

    def test_ticket_pages_compact_navigation(self):
        _, info = paginate_tickets(list(range(250)), "12")
        self.assertEqual(info["numbers"], [1, 10, 11, 12, 13, 14, 25])
        self.assertEqual(paginate_tickets(list(range(10)))[1]["pages"], 1)

    def test_inventory_filters_before_pagination_and_keeps_order(self):
        rows = [{"id": f"s3-{n:02d}", "name": f"training-bucket-{n:02d}", "service": "S3"}
                for n in range(23, 0, -1)]
        rows += [{"id": "i-demo", "name": "training-bucket-instance", "service": "EC2"}]
        seen = []
        for page, size in (("1", 10), ("2", 10), ("3", 3)):
            result, info = inventory_page(rows, service="S3", search="TRAINING-BUCKET", requested_page=page)
            self.assertEqual(len(result), size)
            self.assertEqual(info["matching"], 23)
            self.assertEqual(info["pages"], 3)
            seen.extend(row["id"] for row in result)
        self.assertEqual(seen, [f"s3-{n:02d}" for n in range(1, 24)])
        result, info = inventory_page(rows, search=" s3-23 ", requested_page="99")
        self.assertEqual([row["id"] for row in result], ["s3-23"])
        self.assertEqual(info["page"], 1)

    def test_inventory_matches_canonical_and_legacy_names_with_stable_ties(self):
        original = "northstar-lab-long-technical-bucket"
        rows = [{"id": "s3-b", "name": original, "service": "S3"},
                {"id": "i-02", "name": "same", "service": "EC2"},
                {"id": "i-01", "name": "same", "service": "EC2"}]
        alias = lambda name: "northstar-inc0001-bucket (legacy)" if name == original else name
        for query in ("INC0001", "long-technical", "S3-B"):
            result, info = inventory_page(rows, search=query, label=alias)
            self.assertEqual([row["id"] for row in result], ["s3-b"])
        result, _ = inventory_page(rows)
        self.assertEqual([row["id"] for row in result], ["i-01", "i-02", "s3-b"])

    def test_inventory_empty_invalid_and_large_page_inputs(self):
        rows = [{"id": f"s3-{n:02d}", "name": f"bucket-{n:02d}", "service": "S3"} for n in range(11)]
        for value in ("bad", "-1", "0"):
            self.assertEqual(inventory_page(rows, requested_page=value)[1]["page"], 1)
        self.assertEqual(inventory_page(rows, requested_page="9" * 5000)[1]["page"], 2)
        self.assertEqual(inventory_page(rows, search="missing")[1]["matching"], 0)
        self.assertEqual(inventory_page([], requested_page="9")[1]["pages"], 1)
        with self.assertRaises(ValueError):
            inventory_page(rows, service="VPC")
        with self.assertRaises(ValueError):
            inventory_page(rows, search="x" * 121)
