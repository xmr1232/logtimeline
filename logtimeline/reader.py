"""Reading log files into timestamped entries."""

from __future__ import annotations

import io
import itertools
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Callable, List, Optional, Tuple

from .errors import LogTimelineError
from .timestamps import SAMPLE_SIZE, Stamp, TimestampFormat, detect_format

# Terminal colour sequences (CSI) and the remaining control characters are
# removed before anything is printed, so log content cannot drive the terminal.
_ANSI_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def clean_line(raw: str) -> str:
    """One log line without its newline, colour codes or control characters."""
    return _CONTROL.sub("", _ANSI_CSI.sub("", raw.rstrip("\n")))


@dataclass
class Entry:
    """One timestamped log record: its first line plus any continuation lines."""

    ts: datetime
    label: str
    path: str
    line: int
    lines: List[str]
    order: int

    @property
    def message(self) -> str:
        return "\n".join(self.lines)


@dataclass
class FileReport:
    """What happened to one input file, for ``--stats`` and ``--json``."""

    path: str
    label: str
    time_format: Optional[str] = None  # None: no supported format was found
    sampled: int = 0  # non-empty lines inspected while auto-detecting
    matched: int = 0  # of those, the ones that carried the detected format
    parsed: int = 0  # timestamped entries found in the whole file
    kept: int = 0  # entries that fall inside the requested window
    unplaced: int = 0  # non-empty lines before the first timestamp


def open_text(path: str):
    """Open ``path`` as forgiving UTF-8 text; ``"-"`` means standard input."""
    if path == "-":
        return io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8-sig", errors="replace")
    if os.path.isdir(path):
        raise LogTimelineError(f"cannot read {path!r}: it is a directory, not a log file")
    try:
        return open(path, "r", encoding="utf-8-sig", errors="replace")
    except OSError as exc:
        raise LogTimelineError(f"cannot read {path!r}: {exc.strerror or exc}") from exc


def reference_time(path: str) -> datetime:
    """The file's modification time (now for stdin), as an aware datetime.

    Used to supply the year for year-less syslog timestamps.
    """
    try:
        modified = os.path.getmtime(path)
    except OSError:
        return datetime.now().astimezone()
    return datetime.fromtimestamp(modified).astimezone()


def _message_after(line: str, stamp: Stamp) -> str:
    """The log line with its timestamp (and the brackets around it) removed."""
    prefix = line[: stamp.start].strip("[]() \t")
    rest = line[stamp.end :].lstrip("] \t")
    return f"{prefix} {rest}" if prefix else rest


def read_file(
    path: str,
    *,
    label: str,
    default_tz: tzinfo,
    reference: datetime,
    keep: Callable[[datetime], bool],
    order: int,
    time_format: Optional[TimestampFormat] = None,
    sample_size: int = SAMPLE_SIZE,
    json_field: Optional[str] = None,
) -> Tuple[List[Entry], FileReport]:
    """Read one log file into the entries for which ``keep(ts)`` is true.

    A line that does not start with the file's timestamp format continues the
    previous entry (stack traces, printed payloads); lines before the first
    timestamp cannot be placed on a timeline and are only counted.
    ``time_format`` skips auto-detection when given; ``json_field`` names the
    timestamp field of JSON-lines files (default: auto-detect).
    """
    report = FileReport(path=path, label=label)
    entries: List[Entry] = []
    with open_text(path) as handle:
        if time_format is None:
            head = list(itertools.islice(handle, sample_size))
            report.sampled = sum(1 for line in head if line.strip())
            detected = detect_format((clean_line(line) for line in head), json_field=json_field)
            if detected is None:
                report.unplaced = report.sampled
                return entries, report
            time_format, report.matched, _ = detected
            lines = itertools.chain(head, handle)
        else:
            lines = handle
        report.time_format = time_format.name

        year_cache = {}
        current: Optional[Entry] = None
        for number, raw in enumerate(lines, start=1):
            line = clean_line(raw)
            if not line.strip():
                continue
            stamp = time_format.parse(line, default_tz, reference, year_cache)
            if stamp is None:
                if current is None:
                    report.unplaced += 1
                else:
                    current.lines.append(line)
                continue
            report.parsed += 1
            current = Entry(
                ts=stamp.dt,
                label=label,
                path=path,
                line=number,
                lines=[_message_after(line, stamp)],
                order=order,
            )
            if keep(current.ts):
                entries.append(current)
                report.kept += 1
    return entries, report
