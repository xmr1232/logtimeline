"""Tests for reading log files into entries."""

import os
import unittest
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory

from logtimeline.errors import LogTimelineError
from logtimeline.reader import clean_line, read_file
from logtimeline.timestamps import get_format

UTC = timezone.utc
REFERENCE = datetime(2027, 1, 3, tzinfo=UTC)


def always(_ts):
    return True


class ReadFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, data):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as handle:
            handle.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def read(self, path, keep=always, **options):
        return read_file(path, label="test.log", default_tz=UTC, reference=REFERENCE,
                         keep=keep, order=0, **options)

    def test_continuation_lines_join_the_previous_entry(self):
        path = self.write("app.log", '2026-12-19T14:03:10Z ERROR boom\n'
                                     'Traceback (most recent call last):\n'
                                     '  File "x.py", line 1\n'
                                     '2026-12-19T14:03:11Z INFO next\n')
        entries, report = self.read(path)
        self.assertEqual([entry.line for entry in entries], [1, 4])
        self.assertEqual(entries[0].lines, ["ERROR boom", "Traceback (most recent call last):",
                                            '  File "x.py", line 1'])
        self.assertEqual((report.time_format, report.parsed, report.kept, report.unplaced),
                         ("iso8601", 2, 2, 0))

    def test_lines_before_the_first_timestamp_are_counted_not_emitted(self):
        path = self.write("app.log", "Starting service v1.2\n\n2026-12-19T14:03:10Z first\n")
        entries, report = self.read(path)
        self.assertEqual(len(entries), 1)
        self.assertEqual(report.unplaced, 1)

    def test_only_entries_inside_the_window_are_kept(self):
        lines = [f"2026-12-19T14:03:{second:02d}Z n{second}" for second in (5, 10, 15)]
        path = self.write("app.log", "\n".join(lines) + "\n")
        start = datetime(2026, 12, 19, 14, 3, 10, tzinfo=UTC)
        end = datetime(2026, 12, 19, 14, 3, 15, tzinfo=UTC)
        entries, report = self.read(path, keep=lambda ts: start <= ts <= end)
        self.assertEqual([entry.lines[0] for entry in entries], ["n10", "n15"])  # bounds inclusive
        self.assertEqual((report.parsed, report.kept), (3, 2))

    def test_missing_file_is_a_clear_error(self):
        with self.assertRaises(LogTimelineError) as caught:
            self.read(os.path.join(self.tmp.name, "nope.log"))
        self.assertIn("nope.log", str(caught.exception))

    def test_directory_is_a_clear_error(self):
        with self.assertRaises(LogTimelineError):
            self.read(self.tmp.name)

    def test_unsupported_format_reports_none(self):
        path = self.write("notes.txt", "just some text\nwithout timestamps\n")
        entries, report = self.read(path)
        self.assertEqual((entries, report.time_format, report.unplaced), ([], None, 2))

    def test_colour_codes_and_control_characters_are_removed(self):
        path = self.write("app.log", "\x1b[32m2026-12-19T14:03:10Z\x1b[0m ok\x07\r\n")
        entries, _ = self.read(path)
        self.assertEqual(entries[0].lines, ["ok"])

    def test_byte_order_mark_is_ignored(self):
        path = self.write("app.log", b"\xef\xbb\xbf2026-12-19T14:03:10Z hi\n")
        entries, _ = self.read(path)
        self.assertEqual(len(entries), 1)

    def test_syslog_year_comes_from_the_file_modification_time(self):
        path = self.write("daemon.log", "Jan  3 08:00:00 host starting\n")
        written = datetime(2027, 1, 3, 18, 0).timestamp()
        os.utime(path, (written, written))
        entries, report = self.read(path)
        self.assertEqual((entries[0].ts.year, entries[0].ts.month), (2027, 1))
        self.assertEqual(report.time_format, "syslog")

    def test_forced_format_skips_detection(self):
        path = self.write("odd.log", "header\n2026-12-19T14:03:10Z x\n")
        entries, report = self.read(path, time_format=get_format("iso8601"))
        self.assertEqual((len(entries), report.sampled), (1, 0))


class CleanLineTests(unittest.TestCase):
    def test_removes_newline_colour_codes_and_control_characters(self):
        self.assertEqual(clean_line("\x1b[31m  at foo\x1b[0m\r\n"), "  at foo")

    def test_keeps_tabs(self):
        self.assertEqual(clean_line("a\tb\n"), "a\tb")


if __name__ == "__main__":
    unittest.main()
