"""End-to-end tests: run the command line on small log files and check its output."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import unittest
from datetime import datetime
from tempfile import TemporaryDirectory

from logtimeline import __version__
from logtimeline.cli import main

APP_LOG = """\
2026-12-19T13:03:09.512+00:00 INFO  request started GET /api/orders id=4821
2026-12-19T13:03:10.004+00:00 ERROR Unhandled exception while listing orders
Traceback (most recent call last):
  File "app/orders.py", line 88, in list_orders
2026-12-19T13:03:14.220+00:00 INFO  request finished GET /api/orders id=4821 status=500
"""
ACCESS_LOG = """\
93.184.216.34 - - [19/Dec/2026:14:03:09 +0100] "GET /api/orders HTTP/1.1" 500 4708
93.184.216.34 - - [19/Dec/2026:14:03:20 +0100] "GET / HTTP/1.1" 200 3120
"""
WORKER_LOG = """\
Dec 19 08:03:08 worker[712]: job 5517 started (charge_order)
Dec 19 08:03:12 worker[712]: job 5517 failed: connection refused
Dec 19 08:03:13 worker[712]: retrying job 5517 in 30s
"""

_ROW = re.compile(r"^(?P<time>\S+ \S+(?:\.\d+)?)\s+(?P<zone>\S+)\s+(?P<source>\S+)\s+(?P<message>.*)$")


def run(*argv):
    """Run the CLI in-process; return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main([str(arg) for arg in argv])
    return code, out.getvalue(), err.getvalue()


def row_of(text):
    found = _ROW.match(text)
    assert found, text
    return found.groupdict()


def entries_of(output):
    """The timestamped rows of a text timeline, as dicts (continuation lines dropped)."""
    return [row_of(line) for line in output.splitlines() if not line.startswith("    | ")]


class CliTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = self.write("app.log", APP_LOG)
        self.access = self.write("access.log", ACCESS_LOG)
        self.worker = self.write("worker.log", WORKER_LOG)
        written = datetime(2026, 12, 19, 23, 0).timestamp()  # fixes the syslog year
        os.utime(self.worker, (written, written))

    def write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return path


class TimelineTests(CliTestCase):
    WHOLE_MINUTE = ("--from", "2026-12-19 13:03:00", "--to", "2026-12-19 13:04:00")

    def timeline(self, *extra):
        code, out, err = run("--tz", "UTC", *self.WHOLE_MINUTE,
                             "--file-tz", f"{self.worker}=-05:00",
                             self.app, self.access, self.worker, *extra)
        return code, [line for line in out.splitlines() if not line.startswith("    |")], err

    def test_merges_files_in_time_order_across_zones(self):
        code, rows, err = self.timeline()
        self.assertEqual(code, 0, err)
        self.assertEqual([row_of(row)["source"] for row in rows], [
            "worker.log:1",   # 08:03:08 in US Eastern  -> 13:03:08 UTC
            "access.log:1",   # 14:03:09 in UTC+1       -> 13:03:09 UTC
            "app.log:1",
            "app.log:2",
            "worker.log:2",
            "worker.log:3",
            "app.log:5",
            "access.log:2",
        ])

    def test_everything_is_normalised_to_the_output_zone(self):
        code, rows, _ = self.timeline("--out-tz", "+01:00")
        self.assertEqual([row_of(row)["time"] for row in rows][:3],
                         ["2026-12-19 14:03:08", "2026-12-19 14:03:09", "2026-12-19 14:03:09.512"])
        self.assertEqual({row_of(row)["zone"] for row in rows}, {"+01:00"})

    def test_window_bounds_are_inclusive_and_naive_bounds_use_tz(self):
        code, out, err = run("--tz", "+01:00", "--from", "2026-12-19 14:03:09",
                             "--to", "2026-12-19T14:03:20", self.access)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(out.splitlines()), 2)

    def test_no_entries_in_window_exits_1(self):
        code, out, err = run("--tz", "UTC", "--from", "2026-12-19 15:00",
                             "--to", "2026-12-19 16:00", self.app)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no entries", err)

    def test_around_window(self):
        code, out, err = run("--tz", "UTC", "--around", "2026-12-19 13:03:10",
                             "--window", "4s", self.app)
        self.assertEqual([entry["source"] for entry in entries_of(out)],
                         ["app.log:1", "app.log:2"])

    def test_last_duration(self):
        code, out, _ = run("--tz", "UTC", "--last", "4s", self.app)
        # ends at 13:03:14.220, so it starts at 13:03:10.220 and keeps only the last entry
        self.assertEqual([entry["source"] for entry in entries_of(out)], ["app.log:5"])

    def test_json_output(self):
        code, out, err = run("--tz", "UTC", "--json", *self.WHOLE_MINUTE, self.app, self.access)
        data = json.loads(out)
        self.assertEqual(code, 0, err)
        self.assertEqual(data["count"], 5)
        self.assertEqual([entry["source"] for entry in data["entries"]],
                         ["access.log", "app.log", "app.log", "app.log", "access.log"])
        self.assertEqual(data["entries"][0]["ts"], "2026-12-19T13:03:09+00:00")
        self.assertEqual(data["entries"][2]["message"].splitlines()[-1],
                         '  File "app/orders.py", line 88, in list_orders')
        self.assertEqual([report["time_format"] for report in data["files"]], ["iso8601", "clf"])
        self.assertEqual(data["window"], {"from": "2026-12-19T13:03:00+00:00",
                                          "to": "2026-12-19T13:04:00+00:00"})

    def test_gap_markers(self):
        code, out, err = run("--tz", "UTC", "--gap", "4s", *self.WHOLE_MINUTE, self.app, self.access)
        self.assertEqual([line for line in out.splitlines() if line.startswith("--- ")],
                         ["--- 4.2s gap ---", "--- 5.8s gap ---"])

    def test_continuation_lines_are_indented(self):
        code, out, err = run("--tz", "UTC", *self.WHOLE_MINUTE, self.app)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.splitlines()[2:4], [
            "    | Traceback (most recent call last):",
            '    |   File "app/orders.py", line 88, in list_orders',
        ])

    def test_stats_go_to_stderr(self):
        code, out, err = self.timeline("--stats")
        self.assertIn("8 entries", err)
        self.assertIn("worker.log  syslog", err)
        self.assertIn("access.log  clf", err)

    def test_labels_override_basenames(self):
        code, out, err = run("--tz", "UTC", *self.WHOLE_MINUTE, "--label", f"api={self.app}", self.app)
        self.assertEqual(entries_of(out)[0]["source"], "api:1")

    def test_globs_are_expanded(self):
        code, out, err = run("--tz", "UTC", *self.WHOLE_MINUTE,
                             "--file-tz", f"{self.worker}=-05:00",
                             os.path.join(self.tmp.name, "*.log"))
        self.assertEqual(code, 0, err)
        self.assertEqual({entry["source"].split(":")[0] for entry in entries_of(out)},
                         {"access.log", "app.log", "worker.log"})


class ErrorTests(CliTestCase):
    def assert_error(self, *argv):
        code, out, err = run(*argv)
        self.assertEqual(code, 2, err)
        self.assertTrue(err.startswith("logtimeline: error: "), err)
        self.assertEqual(out, "")
        return err

    def test_missing_file(self):
        self.assert_error("--from", "2026-12-19 13:03", os.path.join(self.tmp.name, "missing.log"))

    def test_from_not_before_to(self):
        err = self.assert_error("--from", "2026-12-19 13:05", "--to", "2026-12-19 13:04", self.app)
        self.assertIn("not before", err)

    def test_unknown_zone(self):
        self.assert_error("--tz", "Mars/Olympus", "--from", "2026-12-19 13:03", self.app)

    def test_no_window(self):
        self.assert_error(self.app)

    def test_conflicting_windows(self):
        self.assert_error("--from", "2026-12-19 13:03", "--last", "5m", self.app)

    def test_window_without_around(self):
        self.assert_error("--window", "5s", "--from", "2026-12-19 13:03", self.app)

    def test_file_tz_for_unknown_file(self):
        self.assert_error("--file-tz", "other.log=UTC", "--from", "2026-12-19 13:03", self.app)

    def test_malformed_pair(self):
        self.assert_error("--file-tz", "UTC", "--from", "2026-12-19 13:03", self.app)

    def test_glob_without_matches(self):
        self.assert_error("--from", "2026-12-19 13:03", os.path.join(self.tmp.name, "*.none"))

    def test_invalid_duration(self):
        self.assert_error("--last", "soon", self.app)

    def test_invalid_datetime(self):
        self.assert_error("--from", "yesterday", "--to", "2026-12-19 13:04", self.app)

    def test_unsupported_format_is_skipped_with_a_warning(self):
        plain = self.write("notes.txt", "no timestamps here\n")
        code, out, err = run("--tz", "UTC", "--from", "2026-12-19 13:03",
                             "--to", "2026-12-19 13:04", self.app, plain)
        self.assertEqual(code, 0, err)
        self.assertIn("warning: no supported timestamp format", err)
        self.assertIn("notes.txt", err)
        code, out, err = run("--tz", "UTC", "--from", "2026-12-19 13:03", plain)
        self.assertEqual(code, 1)
        self.assertIn("warning", err)


class ProcessTests(unittest.TestCase):
    """The ``python -m logtimeline`` entry point, run as a real subprocess."""

    def call(self, *argv, stdin=None):
        return subprocess.run([sys.executable, "-m", "logtimeline", *argv],
                              input=stdin, capture_output=True, text=True)

    def test_version(self):
        result = self.call("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(__version__, result.stdout)

    def test_reads_stdin(self):
        result = self.call("--tz", "UTC", "--last", "1m", "-", stdin="2026-12-19T13:03:10Z from stdin\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "2026-12-19 13:03:10     UTC  stdin:1  from stdin")

    def test_bad_usage_exits_2(self):
        result = self.call("--tz", "nonsense", "--last", "1m", "-")
        self.assertEqual(result.returncode, 2)
        self.assertIn("unknown or unavailable time zone", result.stderr)


if __name__ == "__main__":
    unittest.main()
