"""Tests for JSON-lines logs (pino, Winston, CloudWatch exports)."""

import contextlib
import io
import json
import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory

from logtimeline.cli import main
from logtimeline.reader import read_file
from logtimeline.timestamps import json_format

UTC = timezone.utc
PLUS_ONE = timezone(timedelta(hours=1))
REFERENCE = datetime(2027, 1, 3, tzinfo=UTC)

PINO = '{"level":30,"time":1766148190123,"msg":"job started","jobId":5517}'
WINSTON = '{"level":"info","timestamp":"2026-12-19T14:03:10.123Z","message":"hello"}'
CLOUDWATCH = '{"id":"evt-1","timestamp":1766148190999,"message":"error 500"}'
ASCTIME = '{"levelname":"ERROR","asctime":"2026-12-19 14:03:10,123","message":"boom"}'


def always(_ts):
    return True


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = main([str(arg) for arg in argv])
    return code, out.getvalue(), err.getvalue()


_ROW = re.compile(r"^\S+ \S+\s+\S+\s+(?P<source>\S+)")


def entries_of(output):
    return [
        _ROW.match(line).group("source")
        for line in output.splitlines()
        if not line.startswith("    | ") and not line.startswith("--- ")
    ]


class JsonFormatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, data):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as handle:
            handle.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def read(self, path, **options):
        options.setdefault("time_format", None)
        return read_file(path, label="test.jsonl", default_tz=UTC, reference=REFERENCE,
                         keep=always, order=0, **options)

    def test_pino_epoch_millis(self):
        entries, report = self.read(self.write("pino.jsonl", PINO + "\n"))
        self.assertEqual(entries[0].ts, datetime.fromtimestamp(1766148190.123, tz=UTC))
        self.assertEqual(entries[0].lines, [PINO])  # the record itself is the message
        self.assertEqual(report.time_format, "json")

    def test_winston_iso_string(self):
        entries, _ = self.read(self.write("winston.log", WINSTON + "\n"))
        self.assertEqual(entries[0].ts, datetime(2026, 12, 19, 14, 3, 10, 123000, tzinfo=UTC))

    def test_cloudwatch_and_asctime_fields(self):
        entries, _ = self.read(self.write("mixed.log", CLOUDWATCH + "\n" + ASCTIME + "\n"))
        self.assertEqual([entry.ts for entry in entries], [
            datetime.fromtimestamp(1766148190.999, tz=UTC),
            datetime(2026, 12, 19, 14, 3, 10, 123000, tzinfo=UTC),  # 14:03:10,123 asctime
        ])

    def test_epoch_seconds_field(self):
        entries, _ = self.read(self.write("s.log", '{"ts":1766148190,"msg":"s"}\n'))
        self.assertEqual(entries[0].ts, datetime.fromtimestamp(1766148190, tz=UTC))

    def test_naive_iso_string_uses_the_default_zone(self):
        path = self.write("naive.log", '{"timestamp":"2026-12-19 14:03:10"}\n')
        entries, _ = read_file(path, label="n", default_tz=PLUS_ONE, reference=REFERENCE,
                               keep=always, order=0)
        self.assertEqual(entries[0].ts, datetime(2026, 12, 19, 13, 3, 10, tzinfo=UTC))

    def test_continuation_after_a_json_line(self):
        second = '{"level":40,"time":1766148191123,"msg":"after"}'
        entries, _ = self.read(self.write("p.jsonl", PINO + "\noops\n" + second + "\n"))
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].lines, [PINO, "oops"])
        self.assertEqual(entries[1].lines, [second])

    def test_records_without_a_timestamp_are_undetected(self):
        entries, report = self.read(self.write("plain.jsonl", '{"a":1}\n{"b":"no time"}\n'))
        self.assertEqual((entries, report.time_format, report.unplaced), ([], None, 2))

    def test_non_object_lines_are_not_records(self):
        path = self.write("arr.jsonl", "[1,2]\n")
        entries, report = self.read(path, time_format=json_format())
        self.assertEqual((entries, report.time_format), ([], "json"))

    def test_forced_field_name(self):
        path = self.write("custom.jsonl", '{"logged":"2026-12-19T14:03:10Z","msg":"x"}\n')
        entries, report = self.read(path, time_format=json_format("logged"))
        self.assertEqual((len(entries), report.time_format), (1, "json:logged"))
        self.assertEqual(entries[0].ts, datetime(2026, 12, 19, 14, 3, 10, tzinfo=UTC))

    def test_forced_field_beats_the_common_names(self):
        path = self.write("both.jsonl", '{"logged":"2026-12-19T14:03:10Z","time":1,"msg":"x"}\n')
        entries, _ = self.read(path, time_format=json_format("logged"))
        self.assertEqual(entries[0].ts, datetime(2026, 12, 19, 14, 3, 10, tzinfo=UTC))

    def test_bad_values_are_rejected(self):
        for line in ('{"time":"not-a-date"}', '{"time":true}', '{"time":null}',
                     '{"time":"2026-13-99T00:00:00Z"}', "not json"):
            with self.subTest(line=line):
                entries, report = self.read(self.write("bad.log", line + "\n"))
                self.assertEqual((entries, report.time_format), ([], None))


class JsonCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app = self.write("app.log", (
            "2026-12-19T13:03:09.512+00:00 INFO  request started\n"
            "2026-12-19T13:03:14.220+00:00 INFO  request finished\n"
        ))
        millis = lambda h, m, s, u: int(datetime(2026, 12, 19, h, m, s, u, tzinfo=UTC).timestamp() * 1000)
        self.events = self.write("events.jsonl", "\n".join([
            '{"level":30,"time":%d,"msg":"job started"}' % millis(13, 3, 8, 512000),
            '{"level":50,"time":%d,"msg":"job failed"}' % millis(13, 3, 12, 4000),
            '{"level":30,"time":%d,"msg":"retry scheduled"}' % millis(13, 3, 13, 220000),
        ]) + "\n")

    def write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        return path

    def window(self, *extra):
        return ["--tz", "UTC", "--from", "2026-12-19 13:03:00", "--to", "2026-12-19 13:04:00", *extra]

    def test_json_lines_merge_with_text_logs_in_time_order(self):
        code, out, err = run(*self.window(), self.app, self.events)
        self.assertEqual(code, 0, err)
        sources = [source.split(":")[0] for source in entries_of(out)]
        self.assertEqual(sources, ["events.jsonl", "app.log", "events.jsonl", "events.jsonl", "app.log"])

    def test_json_output_keeps_the_whole_record(self):
        code, out, err = run(*self.window("--json"), self.events)
        data = json.loads(out)
        self.assertEqual(code, 0, err)
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["files"][0]["time_format"], "json")
        # the whole JSON record is the message, and it stays valid JSON
        record = json.loads(data["entries"][0]["message"])
        self.assertEqual(record["msg"], "job started")
        self.assertEqual(data["entries"][0]["ts"], data["entries"][0]["time"])

    def test_json_field_option(self):
        custom = self.write("custom.jsonl", '{"logged":"2026-12-19T13:03:10Z","msg":"x"}\n')
        code, out, err = run(*self.window(), custom)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("warning: no supported timestamp format", err)
        code, out, err = run(*self.window("--json-field", "logged"), custom)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(entries_of(out)), 1)
        self.assertIn("logged", out)

    def test_json_field_rejects_empty_name(self):
        code, out, err = run(*self.window("--json-field", ""), self.events)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("field name must not be empty", err)

    def test_stats_report_the_json_format(self):
        code, out, err = run(*self.window("--stats"), self.events)
        self.assertIn("events.jsonl  json", err)


if __name__ == "__main__":
    unittest.main()
