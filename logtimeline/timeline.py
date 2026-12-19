"""Merging entries into one timeline and rendering it."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Iterable, Iterator, List, Optional, Sequence

from .reader import Entry, FileReport

CONTINUATION_PREFIX = "    | "
_STAMP_WIDTH = 23  # len("2026-12-19 14:03:10.123")


def merge(entries: Iterable[Entry]) -> List[Entry]:
    """Sort entries by time; ties break by input order, then line number."""
    return sorted(entries, key=lambda entry: (entry.ts, entry.order, entry.line))


def describe_zone(zone: tzinfo) -> str:
    return getattr(zone, "key", None) or str(zone)


def format_stamp(dt: datetime, zone: tzinfo, width: int = _STAMP_WIDTH) -> str:
    """``dt`` in ``zone`` as ``YYYY-MM-DD HH:MM:SS[.fff] ZONE``, padded to ``width``."""
    local = dt.astimezone(zone)
    text = local.strftime("%Y-%m-%d %H:%M:%S")
    if local.microsecond % 1000:
        text += f".{local.microsecond:06d}"
    elif local.microsecond:
        text += f".{local.microsecond // 1000:03d}"
    return f"{text:<{width}} {local.tzname() or ''}"


def humanize(delta: timedelta) -> str:
    seconds = delta.total_seconds()
    if seconds < 60:
        return f"{seconds:.1f}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m {int(seconds % 60):02d}s"
    return f"{int(seconds // 3600)}h {int(seconds % 3600 // 60):02d}m"


def render_text(
    entries: Sequence[Entry],
    zone: tzinfo,
    gap: Optional[timedelta] = None,
) -> Iterator[str]:
    """One line per entry, continuation lines indented, optional gap markers."""
    width = _STAMP_WIDTH + (3 if any(entry.ts.microsecond % 1000 for entry in entries) else 0)
    previous: Optional[datetime] = None
    for entry in entries:
        if gap is not None and previous is not None and entry.ts - previous > gap:
            yield f"--- {humanize(entry.ts - previous)} gap ---"
        yield f"{format_stamp(entry.ts, zone, width)}  {entry.label}:{entry.line}  {entry.lines[0]}"
        for extra in entry.lines[1:]:
            yield CONTINUATION_PREFIX + extra
        previous = entry.ts


def render_json(
    entries: Sequence[Entry],
    reports: Sequence[FileReport],
    zone: tzinfo,
    start: Optional[datetime],
    end: Optional[datetime],
) -> str:
    payload = {
        "window": {
            "from": start.isoformat() if start else None,
            "to": end.isoformat() if end else None,
        },
        "zone": describe_zone(zone),
        "count": len(entries),
        "files": [asdict(report) for report in reports],
        "entries": [
            {
                "ts": entry.ts.astimezone(timezone.utc).isoformat(),  # always UTC
                "time": entry.ts.astimezone(zone).isoformat(),  # in the requested zone
                "source": entry.label,
                "path": entry.path,
                "line": entry.line,
                "message": entry.message,
            }
            for entry in entries
        ],
    }
    return json.dumps(payload, indent=2)
