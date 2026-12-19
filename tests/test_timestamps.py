"""Tests for timestamp format detection, parsing and zone specs."""

import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from logtimeline.errors import LogTimelineError
from logtimeline.timestamps import detect_format, get_format, resolve_zone

UTC = timezone.utc
PLUS_TWO = timezone(timedelta(hours=2))
#: Stands in for a file's modification time: just after New Year 2027.
REFERENCE = datetime(2027, 1, 3, 12, 0, tzinfo=UTC)


def parse(fmt_name, line, tz=UTC, reference=REFERENCE):
    return get_format(fmt_name).parse(line, tz, reference)


def iana_available():
    try:
        ZoneInfo("Europe/Copenhagen")
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        return False
    return True


class Iso8601Tests(unittest.TestCase):
    def test_offset_and_milliseconds(self):
        line = "2026-12-19T14:03:10.123+02:00 INFO hello"
        stamp = parse("iso8601", line)
        self.assertEqual(stamp.dt, datetime(2026, 12, 19, 12, 3, 10, 123000, tzinfo=UTC))
        self.assertEqual((stamp.start, line[stamp.end:]), (0, " INFO hello"))

    def test_z_suffix(self):
        stamp = parse("iso8601", "2026-12-19 13:03:10Z hello")
        self.assertEqual(stamp.dt, datetime(2026, 12, 19, 13, 3, 10, tzinfo=UTC))

    def test_bracketed_naive_stamp_uses_the_default_zone(self):
        stamp = parse("iso8601", "[2026-12-19 14:03:10] INFO x", tz=PLUS_TWO)
        self.assertEqual(stamp.dt, datetime(2026, 12, 19, 12, 3, 10, tzinfo=UTC))
        self.assertEqual(stamp.start, 1)

    def test_offset_without_colon(self):
        stamp = parse("iso8601", "2026-12-19T14:03:10+0200 x")
        self.assertEqual(stamp.dt.utcoffset(), timedelta(hours=2))
        self.assertEqual(stamp.dt.astimezone(UTC).hour, 12)

    def test_nanoseconds_are_cut_to_microseconds(self):
        stamp = parse("iso8601", "2026-12-19T14:03:10.123456789Z x")
        self.assertEqual(stamp.dt.microsecond, 123456)

    def test_impossible_date_is_rejected(self):
        self.assertIsNone(parse("iso8601", "2026-13-45 25:61:61 x"))
        self.assertIsNone(parse("iso8601", "2026-02-30 00:00:00 x"))

    def test_number_cannot_run_on_past_the_timestamp(self):
        self.assertIsNone(parse("iso8601", "2026-12-19 14:03:101 x"))

    def test_indented_line_is_not_a_timestamp(self):
        self.assertIsNone(parse("iso8601", "    2026-12-19T14:03:10Z continuation"))


class OtherFormatsTests(unittest.TestCase):
    def test_access_log_line(self):
        line = '93.184.216.34 - - [19/Dec/2026:14:03:09 +0100] "GET / HTTP/1.1" 200 3120'
        stamp = parse("clf", line)
        self.assertEqual(stamp.dt, datetime(2026, 12, 19, 13, 3, 9, tzinfo=UTC))
        self.assertEqual(line[: stamp.start], '93.184.216.34 - - [')
        self.assertEqual(line[stamp.end:], '] "GET / HTTP/1.1" 200 3120')

    def test_access_log_line_without_offset_uses_the_default_zone(self):
        stamp = parse("clf", '[19/Dec/2026:14:03:09] "GET / HTTP/1.1"', tz=PLUS_TWO)
        self.assertEqual(stamp.dt.astimezone(UTC).hour, 12)

    def test_syslog_year_is_inferred_from_the_reference_time(self):
        # The file was last written on 3 January 2027: "Dec 31" is from 2026,
        # "Jan 3" from 2027 and nothing may lie in the future.
        self.assertEqual(parse("syslog", "Dec 31 23:59:59 host stop").dt.year, 2026)
        self.assertEqual(parse("syslog", "Jan  3 08:00:00 host start").dt.year, 2027)

    def test_syslog_naive_stamp_uses_the_default_zone(self):
        eastern = timezone(timedelta(hours=-5))
        stamp = parse("syslog", "Dec 19 08:03:08 worker: job started", tz=eastern)
        self.assertEqual(stamp.dt, datetime(2026, 12, 19, 13, 3, 8, tzinfo=UTC))

    def test_syslog_with_year_and_offset(self):
        stamp = parse("syslog_year", "Dec 19 2026 14:03:10 +0200 host msg")
        self.assertEqual(stamp.dt, datetime(2026, 12, 19, 12, 3, 10, tzinfo=UTC))

    def test_slash_date(self):
        stamp = parse("slash_date", "2026/12/19 14:03:10 [error] 1#1: oops")
        self.assertEqual(stamp.dt, datetime(2026, 12, 19, 14, 3, 10, tzinfo=UTC))
        self.assertEqual(stamp.end, 19)

    def test_epoch_seconds_and_milliseconds(self):
        expected = datetime.fromtimestamp(1797685390, tz=UTC)
        self.assertEqual(parse("epoch", "1797685390 info").dt, expected)
        self.assertEqual(parse("epoch", "1797685390000 info").dt, expected)
        self.assertEqual(parse("epoch", "1797685390.5 info").dt, expected + timedelta(milliseconds=500))


class DetectFormatTests(unittest.TestCase):
    def test_picks_the_majority_format(self):
        lines = [
            "2026-12-19T14:03:10Z a",
            "2026-12-19 14:03:11Z b",
            "plain text",
            "",
            "[19/Dec/2026:14:03:12 +0000] c",
        ]
        self.assertEqual(detect_format(lines)[:2], (get_format("iso8601"), 2))

    def test_access_log(self):
        lines = ['10.0.0.1 - - [19/Dec/2026:14:03:12 +0000] "GET / 200', '10.0.0.2 - - [19/Dec/2026:14:03:13 +0000] "GET / 200']
        self.assertEqual(detect_format(lines)[0].name, "clf")

    def test_plain_text_has_no_format(self):
        self.assertIsNone(detect_format(["hello world", "second line"]))


class ResolveZoneTests(unittest.TestCase):
    def test_utc_aliases(self):
        for spec in ("UTC", "utc", "GMT", "Z"):
            self.assertIs(resolve_zone(spec), UTC)

    def test_fixed_offsets(self):
        self.assertEqual(resolve_zone("+02:00").utcoffset(None), timedelta(hours=2))
        self.assertEqual(resolve_zone("-0500").utcoffset(None), timedelta(hours=-5))
        self.assertEqual(resolve_zone("+02:00").tzname(None), "+02:00")

    def test_local_is_the_current_offset(self):
        self.assertEqual(resolve_zone("local").utcoffset(None), datetime.now().astimezone().utcoffset())

    def test_invalid_specs_raise(self):
        for spec in ("Mars/Olympus_Mons", "+25:00", "now", ""):
            with self.subTest(spec=spec), self.assertRaises(LogTimelineError):
                resolve_zone(spec)

    @unittest.skipUnless(iana_available(), "IANA time zone data is not installed")
    def test_iana_name_applies_daylight_saving(self):
        zone = resolve_zone("Europe/Copenhagen")
        self.assertEqual(datetime(2026, 7, 1, tzinfo=zone).utcoffset(), timedelta(hours=2))
        self.assertEqual(datetime(2026, 1, 1, tzinfo=zone).utcoffset(), timedelta(hours=1))


if __name__ == "__main__":
    unittest.main()
