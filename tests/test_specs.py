"""Tests for parsing command-line durations and datetimes."""

import unittest
from datetime import datetime, timedelta, timezone

from logtimeline.errors import LogTimelineError
from logtimeline.specs import parse_datetime_arg, parse_duration

UTC = timezone.utc
EASTERN = timezone(timedelta(hours=-5))


class DurationTests(unittest.TestCase):
    def test_plain_number_is_seconds(self):
        self.assertEqual(parse_duration("30", "--window"), timedelta(seconds=30))

    def test_units_and_compound_values(self):
        self.assertEqual(parse_duration("500ms", "--gap"), timedelta(milliseconds=500))
        self.assertEqual(parse_duration("45s", "--gap"), timedelta(seconds=45))
        self.assertEqual(parse_duration("1h30m", "--last"), timedelta(hours=1, minutes=30))
        self.assertEqual(parse_duration("2d", "--last"), timedelta(days=2))
        self.assertEqual(parse_duration("1.5m", "--last"), timedelta(seconds=90))

    def test_rejects_garbage_and_non_positive_values(self):
        for bad in ("", "soon", "5x", "-5s", "1h 30", "0s"):
            with self.subTest(bad=bad), self.assertRaises(LogTimelineError):
                parse_duration(bad, "--last")


class DatetimeArgTests(unittest.TestCase):
    def test_date_only_is_midnight_in_the_default_zone(self):
        value = parse_datetime_arg("2026-12-19", EASTERN, "--from")
        self.assertEqual(value, datetime(2026, 12, 19, tzinfo=EASTERN))

    def test_own_offset_wins_over_the_default_zone(self):
        value = parse_datetime_arg("2026-12-19T14:03:10+02:00", EASTERN, "--to")
        self.assertEqual(value, datetime(2026, 12, 19, 12, 3, 10, tzinfo=UTC))

    def test_naive_value_uses_the_default_zone(self):
        value = parse_datetime_arg("2026-12-19 14:03:10.5", EASTERN, "--from")
        self.assertEqual(value, datetime(2026, 12, 19, 19, 3, 10, 500000, tzinfo=UTC))

    def test_rejects_invalid_values(self):
        for bad in ("yesterday", "2026-12-19 25:00:00", "2026-13-01", "2026-12-19 14:03:10Zulu"):
            with self.subTest(bad=bad), self.assertRaises(LogTimelineError):
                parse_datetime_arg(bad, UTC, "--from")


if __name__ == "__main__":
    unittest.main()
