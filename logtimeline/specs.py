"""Parsers for the values users type on the command line."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, tzinfo

from .errors import LogTimelineError
from .timestamps import fraction_to_micros, offset_zone

_DATETIME_ARG = re.compile(
    r"""^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})
        (?:[T ](?P<hour>\d{2}):(?P<minute>\d{2})
            (?::(?P<second>\d{2})(?:[.,](?P<frac>\d{1,6}))?)?
        )?
        (?P<tz>Z|[+-]\d{2}:?\d{2})?$""",
    re.VERBOSE,
)

_DURATION_TOKEN = re.compile(r"(\d+(?:\.\d+)?)[ \t]*(ms|s|m|h|d|w)")
_DURATION_SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def parse_datetime_arg(text: str, default_tz: tzinfo, option: str) -> datetime:
    """Parse ``YYYY-MM-DD`` or ``YYYY-MM-DD HH:MM:SS[.fff]`` (``T`` allowed).

    A value that carries its own offset (``Z``, ``+02:00``) keeps it; any
    other value is read as a wall-clock time in ``default_tz``.
    """
    found = _DATETIME_ARG.match(text.strip())
    if found is None:
        raise LogTimelineError(
            f"{option}: invalid datetime {text!r}; expected YYYY-MM-DD HH:MM:SS"
        )
    groups = found.groupdict()
    try:
        naive = datetime(
            int(groups["year"]),
            int(groups["month"]),
            int(groups["day"]),
            int(groups["hour"] or 0),
            int(groups["minute"] or 0),
            int(groups["second"] or 0),
            fraction_to_micros(groups["frac"]) if groups["frac"] else 0,
        )
        zone = offset_zone(groups["tz"]) if groups["tz"] else default_tz
    except ValueError as exc:
        raise LogTimelineError(f"{option}: invalid datetime {text!r} ({exc})") from exc
    return naive.replace(tzinfo=zone)


def parse_duration(text: str, option: str) -> timedelta:
    """Parse ``30``, ``500ms``, ``45s``, ``5m``, ``1h30m`` or ``2d`` into a positive duration."""
    value = text.strip().lower()
    seconds = 0.0
    position = 0
    if value.replace(".", "", 1).isdigit():
        seconds = float(value)
        position = len(value)
    else:
        for token in _DURATION_TOKEN.finditer(value):
            if token.start() != position:
                break
            seconds += float(token.group(1)) * _DURATION_SECONDS[token.group(2)]
            position = token.end()
    if position != len(value) or seconds <= 0:
        raise LogTimelineError(f"{option}: invalid duration {text!r}; expected e.g. 500ms, 30s, 5m, 1h30m, 2d")
    return timedelta(seconds=seconds)
