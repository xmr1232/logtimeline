"""Command-line interface for logtimeline."""

from __future__ import annotations

import argparse
import glob
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import List, Optional, Sequence, Tuple

from . import __version__
from .errors import LogTimelineError
from .reader import Entry, FileReport, read_file, reference_time
from .specs import parse_datetime_arg, parse_duration
from .timestamps import FORMATS, TimestampFormat, get_format, json_format, resolve_zone
from .timeline import describe_zone, merge, render_json, render_text

PROG = "logtimeline"

_EPILOG = """\
examples:
  # everything between two moments; app.log is written in New York time
  logtimeline --from "2026-12-19 14:03:10" --to "2026-12-19 14:03:45" \\
      --file-tz app.log=-05:00 app.log api.log

  # 30 seconds around a failure, as JSON
  logtimeline --around "2026-12-19T20:03:20Z" --json api.log

  # the last two minutes recorded in a file
  logtimeline --last 2m app.log

  # JSON-lines logs (pino, Winston, CloudWatch exports); the time field is
  # auto-detected, or named explicitly:
  logtimeline --last 5m events.jsonl
  logtimeline --json-field logged --last 5m events.jsonl

time zone specs: local, UTC, a fixed offset such as +02:00 or -0500, or an
  IANA name such as Europe/Copenhagen (needs the 'tzdata' package on Windows).
durations: 500ms, 30s, 5m, 1h30m, 2d, 1w.  a bare number is seconds.
exit codes: 0 entries found, 1 no entries in the window, 2 bad input.
"""


@dataclass
class Source:
    """One input file and how to read it."""

    path: str
    label: str
    tz: tzinfo


@dataclass
class Plan:
    sources: List[Source]
    out_zone: tzinfo
    start: Optional[datetime]
    end: Optional[datetime]
    last: Optional[timedelta]
    gap: Optional[timedelta]
    time_format: Optional[TimestampFormat]
    json_field: Optional[str]
    as_json: bool
    show_stats: bool


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description=(
            "Merge log files with different timestamp formats and time zones into one "
            "timeline, normalised to a single zone, for a given time window."
        ),
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("files", nargs="+", metavar="FILE",
                        help="log file to read; shell globs are expanded, '-' is stdin")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    window = parser.add_argument_group("time window (one of --from/--to, --around, --last)")
    window.add_argument("--from", dest="start", metavar="DATETIME",
                        help="first instant to show, inclusive (YYYY-MM-DD HH:MM:SS)")
    window.add_argument("--to", dest="end", metavar="DATETIME",
                        help="last instant to show, inclusive")
    window.add_argument("--around", metavar="DATETIME",
                        help="centre of the window; combined with --window")
    window.add_argument("--window", metavar="DURATION",
                        help="total width of the --around window (default 30s)")
    window.add_argument("--last", metavar="DURATION",
                        help="the final DURATION of recorded time, across all files")

    zones = parser.add_argument_group("time zones")
    zones.add_argument("--tz", metavar="SPEC", default="local",
                       help="zone for timestamps written without an offset and for "
                            "--from/--to/--around values without one (default: local)")
    zones.add_argument("--file-tz", action="append", default=[], metavar="FILE=SPEC",
                       help="override --tz for one input file (repeatable)")
    zones.add_argument("--out-tz", metavar="SPEC",
                       help="zone the timeline is printed in (default: same as --tz)")

    output = parser.add_argument_group("output")
    output.add_argument("--json", action="store_true", help="emit one JSON document")
    output.add_argument("--stats", action="store_true",
                        help="print a per-file summary to stderr")
    output.add_argument("--gap", metavar="DURATION",
                        help="mark silence longer than DURATION between entries")
    output.add_argument("--label", action="append", default=[], metavar="NAME=PATH",
                        help="show NAME instead of the file's basename (repeatable)")
    output.add_argument("--json-field", metavar="FIELD",
                        help="timestamp field of JSON-lines files, e.g. time, timestamp "
                             "or asctime (default: auto-detect among the common names)")
    output.add_argument("--time-format", metavar="NAME", default="auto",
                        choices=["auto"] + [fmt.name for fmt in FORMATS] + ["json"],
                        help="skip auto-detection and parse every file as NAME, "
                             "or 'json' for JSON-lines")
    return parser


def _key(path: str) -> str:
    return path if path == "-" else os.path.normcase(os.path.normpath(path))


def _expand_paths(patterns: Sequence[str]) -> List[str]:
    """Expand globs (cmd.exe does not) and drop duplicates, keeping the given order."""
    paths: List[str] = []
    seen = set()
    for pattern in patterns:
        if any(char in pattern for char in "*?["):
            matches = [path for path in sorted(glob.glob(pattern)) if os.path.isfile(path)]
            if not matches:
                raise LogTimelineError(f"no files match {pattern!r}")
        else:
            matches = [pattern]
        for path in matches:
            if _key(path) not in seen:
                seen.add(_key(path))
                paths.append(path)
    return paths


def _split_pairs(values: Sequence[str], option: str, layout: str) -> List[Tuple[str, str]]:
    """Split repeatable ``A=B`` options into their halves, rejecting malformed ones."""
    pairs = []
    for value in values:
        left, separator, right = value.partition("=")
        if not separator or not left.strip() or not right.strip():
            raise LogTimelineError(f"{option} expects {layout}, got {value!r}")
        pairs.append((left.strip(), right.strip()))
    return pairs


def _build_plan(args: argparse.Namespace) -> Plan:
    default_tz = resolve_zone(args.tz, "--tz")
    out_zone = resolve_zone(args.out_tz or args.tz, "--out-tz" if args.out_tz else "--tz")

    start = end = None
    last = None
    chosen = [
        name for name, given in (
            ("--from/--to", args.start or args.end),
            ("--around", args.around),
            ("--last", args.last),
        ) if given
    ]
    if len(chosen) > 1:
        raise LogTimelineError(
            f"define the window in only one way, not {', '.join(chosen)}"
        )
    if args.window and not args.around:
        raise LogTimelineError("--window only makes sense together with --around")
    if args.start:
        start = parse_datetime_arg(args.start, default_tz, "--from")
    if args.end:
        end = parse_datetime_arg(args.end, default_tz, "--to")
    if args.around:
        middle = parse_datetime_arg(args.around, default_tz, "--around")
        half = parse_duration(args.window or "30s", "--window") / 2
        start, end = middle - half, middle + half
    if args.last:
        last = parse_duration(args.last, "--last")
    if start is None and end is None and last is None:
        raise LogTimelineError(
            "no time window given: use --from/--to, --around [--window] or --last"
        )
    if start is not None and end is not None and start >= end:
        raise LogTimelineError(f"--from ({args.start}) is not before --to ({args.end})")

    paths = _expand_paths(args.files)
    keys = {_key(path) for path in paths}
    labels = {}
    for name, path in _split_pairs(args.label, "--label", "NAME=PATH"):
        if _key(path) not in keys:
            raise LogTimelineError(f"--label refers to {path!r}, which is not an input file")
        labels[_key(path)] = name
    zones = {}
    for path, spec in _split_pairs(args.file_tz, "--file-tz", "FILE=SPEC"):
        if _key(path) not in keys:
            raise LogTimelineError(f"--file-tz refers to {path!r}, which is not an input file")
        zones[_key(path)] = resolve_zone(spec, "--file-tz")

    sources = [
        Source(
            path=path,
            label=labels.get(_key(path), "stdin" if path == "-" else os.path.basename(path)),
            tz=zones.get(_key(path), default_tz),
        )
        for path in paths
    ]
    if args.json_field is not None and not args.json_field.strip():
        raise LogTimelineError("--json-field: field name must not be empty")
    if args.time_format == "auto":
        forced = None
    elif args.time_format == "json":
        forced = json_format(args.json_field)
    else:
        forced = get_format(args.time_format)
    return Plan(
        sources=sources,
        out_zone=out_zone,
        start=start,
        end=end,
        last=last,
        gap=parse_duration(args.gap, "--gap") if args.gap else None,
        time_format=forced,
        json_field=args.json_field,
        as_json=args.json,
        show_stats=args.stats,
    )


def _read_all(plan: Plan) -> Tuple[List[Entry], List[FileReport]]:
    if plan.last is not None:  # the window is only known once everything is read
        def keep(ts: datetime) -> bool:
            return True
    else:
        def keep(ts: datetime) -> bool:
            return (
                (plan.start is None or ts >= plan.start)
                and (plan.end is None or ts <= plan.end)
            )

    entries: List[Entry] = []
    reports: List[FileReport] = []
    for order, source in enumerate(plan.sources):
        items, report = read_file(
            source.path,
            label=source.label,
            default_tz=source.tz,
            reference=reference_time(source.path),
            keep=keep,
            order=order,
            time_format=plan.time_format,
            json_field=plan.json_field,
        )
        reports.append(report)
        if report.time_format is None:
            print(
                f"{PROG}: warning: no supported timestamp format found in {source.path}; "
                "file skipped (see --time-format)",
                file=sys.stderr,
            )
        entries.extend(items)
    return entries, reports


def _print_stats(plan: Plan, reports: List[FileReport], count: int) -> None:
    if plan.start is not None and plan.end is not None:
        zone = plan.out_zone
        window = "{} .. {}".format(
            plan.start.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S"),
            plan.end.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S"),
        )
    else:
        window = "open-ended"
    print(f"{PROG}: {count} entries in {window} ({describe_zone(plan.out_zone)})", file=sys.stderr)
    width = max([len("file")] + [len(report.label) for report in reports])
    row = "{:<{width}}  {:<12} {:>6} {:>8} {:>8}"
    print(row.format("file", "format", "parsed", "in range", "unplaced", width=width), file=sys.stderr)
    for report in reports:
        print(
            row.format(report.label, report.time_format or "none", report.parsed,
                       report.kept, report.unplaced, width=width),
            file=sys.stderr,
        )


def _harden_stdout() -> None:
    # Log content can hold characters the terminal's encoding cannot show;
    # replace them instead of crashing half-way through a timeline.
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(errors="replace")
        except (ValueError, OSError):
            pass


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        plan = _build_plan(args)
        entries, reports = _read_all(plan)

        if plan.last is not None:
            if entries:
                plan.end = max(entry.ts for entry in entries)
                plan.start = plan.end - plan.last
                entries = [entry for entry in entries if entry.ts >= plan.start]
                for report in reports:
                    report.kept = 0
                for entry in entries:
                    reports[entry.order].kept += 1
            else:
                plan.start = plan.end = None

        entries = merge(entries)
        _harden_stdout()
        if plan.as_json:
            print(render_json(entries, reports, plan.out_zone, plan.start, plan.end))
        elif entries:
            print("\n".join(render_text(entries, plan.out_zone, plan.gap)))
        if plan.show_stats:
            _print_stats(plan, reports, len(entries))
        if not entries:
            print(f"{PROG}: no entries found in the window", file=sys.stderr)
            return 1
        return 0
    except LogTimelineError as exc:
        print(f"{PROG}: error: {exc}", file=sys.stderr)
        return 2
    except BrokenPipeError:
        return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
