# logtimeline

**Merge log files with different timestamp formats and time zones into one normalized timeline for a time window.**

A small Python CLI with no dependencies. Give it a time window and any number of log files; it detects each file's timestamp format — including JSON-lines records from pino, Winston or CloudWatch exports — converts everything to one time zone, and prints the entries in true chronological order, as readable text or JSON.

```text
$ logtimeline --from "2026-12-19 13:03:00" --to "2026-12-19 13:04:00" --tz UTC \
    --file-tz examples/worker.log=-05:00 --gap 5s \
    examples/app.log examples/access.log examples/worker.log

2026-12-19 13:03:08     UTC  worker.log:1  worker[712]: job 5517 started (charge_order)
2026-12-19 13:03:09     UTC  access.log:1  93.184.216.34 - - "GET /api/orders HTTP/1.1" 500 4708 "-"
2026-12-19 13:03:09.512 UTC  app.log:1  INFO  request started GET /api/orders id=4821
2026-12-19 13:03:10.004 UTC  app.log:2  ERROR Unhandled exception while listing orders
    | Traceback (most recent call last):
    |   File "app/orders.py", line 88, in list_orders
    |     rows = db.query("SELECT * FROM orders WHERE created_at > %s", since)
    |   File "app/db.py", line 21, in query
    |     raise PoolExhausted("all 20 connections busy")
2026-12-19 13:03:12     UTC  worker.log:2  worker[712]: job 5517 failed: connection refused db-primary:5432
2026-12-19 13:03:13     UTC  worker.log:3  worker[712]: retrying job 5517 in 30s
2026-12-19 13:03:14.220 UTC  app.log:8  INFO  request finished GET /api/orders id=4821 status=500 ms=4708
--- 5.8s gap ---
2026-12-19 13:03:20     UTC  access.log:2  93.184.216.34 - - "GET / HTTP/1.1" 200 3120 "-"
--- 11.9s gap ---
2026-12-19 13:03:31.900 UTC  app.log:9  WARN  pool wait time 8.2s (threshold 2s)
```

Those three files were written in three different formats (ISO 8601, Apache/nginx access log, syslog) and three different zones (UTC, UTC+1, US Eastern). The block above is the unedited output of this command on the files in [`examples/`](examples).

## The problem

When something breaks, the evidence is spread across files that were never meant to be read together:

- the application logs in ISO 8601, the web server in `[19/Dec/2026:14:03:09 +0100]`, a worker in syslog's `Dec 19 08:03:08` with no year and no offset;
- the app server runs in UTC, the load balancer in local time, the database in another region;
- stack traces span several lines, so a naive line-by-line sort breaks records apart and sorts the fragments on their own.

The usual answers are to eyeball two terminal panes side by side and do the time-zone arithmetic in your head, or to reach for a full log navigator. The first is slow and error-prone exactly when you are in a hurry; the second is more tool than the job needs. On Stack Overflow, the recurring answer to ["how do I combine many log files?"](https://stackoverflow.com/questions/33310658/good-design-pattern-for-a-tool-to-combine-many-log-files) is to write your own script that parses, normalizes to UTC and merges — this is that script, written once.

## Why it matters

- **Correct order, without mental arithmetic.** Every timestamp becomes an absolute instant before anything is sorted, so `14:03:09 +0100` lands before `13:03:09.512 UTC` because it happened first.
- **Built around one question: *what happened at 14:03:20?*** You pass a window, not a search query. `--around`, `--last` and `--window` give you the seconds around a failure without scrolling.
- **Zero dependencies.** Copy it onto a server, a container or a jump host: nothing to install but Python 3.10+.
- **Scriptable.** `--json` for anything downstream, meaningful exit codes for shell pipelines and CI.
- **Safe to point at untrusted text.** Colour codes and control characters are stripped from log content before output, so a log line cannot drive your terminal.

## Features

- **Auto-detects each file's timestamp format**: six line-start formats — ISO 8601, Apache/nginx common log format, syslog with and without a year, `YYYY/MM/DD HH:MM:SS` (Go's `log` package, nginx error log), and Unix epoch seconds or milliseconds — plus JSON-lines records (pino, Winston, CloudWatch exports), whose timestamp field is recognized among the common names or named with `--json-field`.
- **Normalizes time zones.** Timestamps with an explicit offset keep it; naive timestamps are read in the zone you declare — globally with `--tz`, or per file with `--file-tz`. Output goes to any zone via `--out-tz`.
- **Time windows three ways:** `--from`/`--to`, `--around` with `--window`, or `--last`.
- **Multi-line records stay whole.** Stack traces and printed payloads are attached to the entry they belong to.
- **Year-less syslog stamps get the right year**, inferred from the file's modification time so a New Year rollover does not put December after January.
- **Readable text or `--json`**, silence markers with `--gap`, per-file diagnostics with `--stats`.
- **Good errors.** Unknown zones, impossible dates, missing files and contradictory options produce one clear line on stderr and exit code 2.

## Technologies

- Python 3.10+ — standard library only (`re`, `datetime`, `zoneinfo`, `dataclasses`, `argparse`, `json`)
- `unittest` for tests; no test framework to install
- GitHub Actions for CI (Linux, macOS and Windows × Python 3.10–3.14)

## Installation

Requires Python 3.10 or newer. Not yet on PyPI — install from a checkout:

```bash
git clone https://github.com/xmr1232/logtimeline.git
cd logtimeline
pip install .
```

Or run it straight from the checkout without installing: `python -m logtimeline --help`.

On Windows, IANA zone names such as `Europe/Copenhagen` need the `tzdata` package (`pip install tzdata`). `local`, `UTC` and fixed offsets such as `+01:00` always work.

## Usage

```text
logtimeline [WINDOW] [ZONES] [OUTPUT] FILE [FILE...]
```

| Group | Option | Meaning |
| --- | --- | --- |
| window | `--from DATETIME`, `--to DATETIME` | inclusive bounds; either may be omitted for an open-ended window |
| window | `--around DATETIME --window DURATION` | a window centred on an instant (default width 30s) |
| window | `--last DURATION` | the final stretch of recorded time, across all files |
| zones | `--tz SPEC` | zone for timestamps written without an offset, and for naive `--from`/`--to` values (default `local`) |
| zones | `--file-tz FILE=SPEC` | override `--tz` for one file; repeatable |
| zones | `--out-tz SPEC` | zone the timeline is printed in (default: same as `--tz`) |
| output | `--json` | one JSON document instead of text |
| output | `--json-field FIELD` | timestamp field of JSON-lines files, e.g. `time`, `timestamp`, `asctime` (default: auto-detect among the common names) |
| output | `--gap DURATION` | print a marker wherever the timeline is silent for longer than this |
| output | `--stats` | per-file summary (format detected, entries parsed, in range, unplaced) on stderr |
| output | `--label NAME=PATH` | show a name instead of the file's basename; repeatable |
| output | `--time-format NAME` | skip auto-detection: `iso8601`, `clf`, `syslog_year`, `syslog`, `slash_date`, `epoch` or `json` |

- **Zone specs:** `local`, `UTC`, a fixed offset (`+02:00`, `-0500`), or an IANA name.
- **Durations:** `500ms`, `30s`, `5m`, `1h30m`, `2d`, `1w`; a bare number is seconds.
- **Files:** globs are expanded by the tool itself, so `*.log` also works from `cmd.exe`; `-` reads standard input.
- **Exit codes:** `0` entries found · `1` nothing in the window · `2` invalid input.

## Examples

The last two minutes of a file, with a marker wherever it went quiet:

```text
$ logtimeline --last 2m --gap 10s --tz UTC examples/app.log

2026-12-19 13:03:09.512 UTC  app.log:1  INFO  request started GET /api/orders id=4821
2026-12-19 13:03:10.004 UTC  app.log:2  ERROR Unhandled exception while listing orders
    | Traceback (most recent call last):
    |   File "app/orders.py", line 88, in list_orders
    |     rows = db.query("SELECT * FROM orders WHERE created_at > %s", since)
    |   File "app/db.py", line 21, in query
    |     raise PoolExhausted("all 20 connections busy")
2026-12-19 13:03:14.220 UTC  app.log:8  INFO  request finished GET /api/orders id=4821 status=500 ms=4708
--- 17.7s gap ---
2026-12-19 13:03:31.900 UTC  app.log:9  WARN  pool wait time 8.2s (threshold 2s)
```

The same minute as the introduction, printed in Copenhagen time with a per-file summary (`--stats` goes to stderr, so it never pollutes a pipe):

```text
$ logtimeline --from "2026-12-19 13:03:00" --to "2026-12-19 13:04:00" --tz UTC \
    --out-tz Europe/Copenhagen --file-tz examples/worker.log=-05:00 --stats \
    examples/app.log examples/access.log examples/worker.log

logtimeline: 9 entries in 2026-12-19 14:03:00 .. 2026-12-19 14:04:00 (Europe/Copenhagen)
file        format       parsed in range unplaced
app.log     iso8601           4        4        0
access.log  clf               2        2        0
worker.log  syslog            3        3        0
2026-12-19 14:03:08     CET  worker.log:1  worker[712]: job 5517 started (charge_order)
2026-12-19 14:03:09     CET  access.log:1  93.184.216.34 - - "GET /api/orders HTTP/1.1" 500 4708 "-"
2026-12-19 14:03:09.512 CET  app.log:1  INFO  request started GET /api/orders id=4821
2026-12-19 14:03:10.004 CET  app.log:2  ERROR Unhandled exception while listing orders
    | Traceback (most recent call last):
    |   File "app/orders.py", line 88, in list_orders
    |     rows = db.query("SELECT * FROM orders WHERE created_at > %s", since)
    |   File "app/db.py", line 21, in query
    |     raise PoolExhausted("all 20 connections busy")
2026-12-19 14:03:12     CET  worker.log:2  worker[712]: job 5517 failed: connection refused db-primary:5432
2026-12-19 14:03:13     CET  worker.log:3  worker[712]: retrying job 5517 in 30s
2026-12-19 14:03:14.220 CET  app.log:8  INFO  request finished GET /api/orders id=4821 status=500 ms=4708
2026-12-19 14:03:20     CET  access.log:2  93.184.216.34 - - "GET / HTTP/1.1" 200 3120 "-"
2026-12-19 14:03:31.900 CET  app.log:9  WARN  pool wait time 8.2s (threshold 2s)
```

JSON-lines records — a fourth format here (see the `json` row of the summary) — are detected automatically and interleaved with the other files; the records themselves stay intact in the output:

```text
$ logtimeline --from "2026-12-19 13:03:00" --to "2026-12-19 13:04:00" --tz UTC \
    --file-tz examples/worker.log=-05:00 --stats \
    examples/app.log examples/access.log examples/worker.log examples/events.jsonl

logtimeline: 12 entries in 2026-12-19 13:03:00 .. 2026-12-19 13:04:00 (UTC)
file          format       parsed in range unplaced
app.log       iso8601           4        4        0
access.log    clf               2        2        0
worker.log    syslog            3        3        0
events.jsonl  json              3        3        0
2026-12-19 13:03:08     UTC  worker.log:1  worker[712]: job 5517 started (charge_order)
2026-12-19 13:03:08.512 UTC  events.jsonl:1  {"level":30,"time":1797685388512,"msg":"job 5517 started","jobId":5517}
2026-12-19 13:03:09     UTC  access.log:1  93.184.216.34 - - "GET /api/orders HTTP/1.1" 500 4708 "-"
2026-12-19 13:03:09.512 UTC  app.log:1  INFO  request started GET /api/orders id=4821
2026-12-19 13:03:10.004 UTC  app.log:2  ERROR Unhandled exception while listing orders
    | Traceback (most recent call last):
    |   File "app/orders.py", line 88, in list_orders
    |     rows = db.query("SELECT * FROM orders WHERE created_at > %s", since)
    |   File "app/db.py", line 21, in query
    |     raise PoolExhausted("all 20 connections busy")
2026-12-19 13:03:12     UTC  worker.log:2  worker[712]: job 5517 failed: connection refused db-primary:5432
2026-12-19 13:03:12.004 UTC  events.jsonl:2  {"level":50,"time":1797685392004,"msg":"job 5517 failed","err":{"type":"ECONNREFUSED","port":5432}}
2026-12-19 13:03:13     UTC  worker.log:3  worker[712]: retrying job 5517 in 30s
2026-12-19 13:03:13.220 UTC  events.jsonl:3  {"level":30,"time":1797685393220,"msg":"job 5517 retry scheduled","delayMs":30000}
2026-12-19 13:03:14.220 UTC  app.log:8  INFO  request finished GET /api/orders id=4821 status=500 ms=4708
2026-12-19 13:03:20     UTC  access.log:2  93.184.216.34 - - "GET / HTTP/1.1" 200 3120 "-"
2026-12-19 13:03:31.900 UTC  app.log:9  WARN  pool wait time 8.2s (threshold 2s)
```

The JSON-lines time field is recognized automatically among the common names (`time` for pino, `timestamp` for Winston and CloudWatch, `asctime` for Python's JSON formatter, and others). If yours is called something else, name it with `--json-field` (shown here on the same file, where `time` is also the auto-detected choice):

```bash
logtimeline --json-field time --last 5m --tz UTC examples/events.jsonl
```

Machine-readable output. `ts` is always UTC; `time` is the same instant in the output zone:

```text
$ logtimeline --last 2s --tz UTC --json examples/app.log

{
  "window": {
    "from": "2026-12-19T13:03:29.900000+00:00",
    "to": "2026-12-19T13:03:31.900000+00:00"
  },
  "zone": "UTC",
  "count": 1,
  "files": [
    {
      "path": "examples/app.log",
      "label": "app.log",
      "time_format": "iso8601",
      "sampled": 9,
      "matched": 4,
      "parsed": 4,
      "kept": 1,
      "unplaced": 0
    }
  ],
  "entries": [
    {
      "ts": "2026-12-19T13:03:31.900000+00:00",
      "time": "2026-12-19T13:03:31.900000+00:00",
      "source": "app.log",
      "path": "examples/app.log",
      "line": 9,
      "message": "WARN  pool wait time 8.2s (threshold 2s)"
    }
  ]
}
```

Read from standard input instead of a file, so logs can come straight from a pipe:

```text
$ cat examples/app.log | logtimeline --last 2s --tz UTC -
2026-12-19 13:03:31.900 UTC  stdin:9  WARN  pool wait time 8.2s (threshold 2s)
```

## How it works

1. **Detect.** The first 400 lines of each file are matched against the six format patterns and JSON-lines parsing (a line that parses as a JSON object carrying a timestamp); the format with the most hits wins (`--time-format` overrides).
2. **Parse.** Each line that starts with that format becomes an entry with an aware `datetime`. Indented lines and lines without a timestamp continue the previous entry.
3. **Normalize.** Every timestamp is an absolute instant: naive stamps take the declared zone, stamps with an offset keep it.
4. **Merge.** Entries are sorted by instant, with input order and line number as tie-breakers, so equal timestamps never shuffle between runs.
5. **Render.** The window is applied and the result is printed in the requested zone.

## Testing

```bash
python -m unittest discover -s tests -v
```

85 tests, no third-party framework required:

- unit tests for timestamp parsing, format detection (including JSON-lines records), zone specs and durations;
- reader tests for multi-line records, encoding, control-character stripping and year inference;
- end-to-end tests that run the command line on temporary log files and assert on exit codes, output order, JSON shape and error messages.

The IANA daylight-saving test is skipped automatically where time zone data is not installed.

Verified locally on Windows with Python 3.10.22, 3.12.16 and 3.15.3: 85 tests pass on each (the IANA test is skipped on 3.10 and 3.15, which lack `tzdata`). CI runs the same suite on Linux, macOS and Windows for Python 3.10–3.14.

## Limitations

- **Timestamps must start the line, or sit in a top-level JSON field.** An optional `[`, or the `host ident user [` of an access log, may precede a line-start timestamp; JSON-lines records must carry their timestamp in a top-level field. Nested time fields and formats with the time elsewhere in the line are not supported yet.
- **One format per file.** A line in a different timestamp format is treated as a continuation of the previous entry.
- **Naive timestamps are read with the zone you declare.** During a daylight-saving change-over an ambiguous local time cannot be resolved from the log alone, and `local` uses this machine's *current* offset as a fixed offset.
- **The whole window is held in memory.** Files are read line by line, but every entry inside the window is kept.
- **No content filtering.** Match messages with `grep` or `rg` on the output.
- **Not a log navigator.** For interactive exploration of large or exotic logs, [lnav](https://lnav.org) is the mature choice; `logtimeline` is deliberately the small, scriptable tool for one question.

## Future improvements

- JSON-lines timestamps from nested fields (e.g. `metadata.timestamp`) and human-readable record rendering (`msg`/`level` instead of the raw JSON).
- Content filtering (`--grep`) and level highlighting.
- A `--follow` mode that watches files and prints new entries as they arrive.
- A streaming k-way merge for pre-sorted inputs, to bound memory on huge windows.
- Publish to PyPI.

## License

[MIT](LICENSE)
