"""Timestamp formats: detection and parsing for common log-line prefixes.

Every format recognises itself at the start of a line and turns what it
matched into an *aware* ``datetime``.  Timestamps written without an offset
(the common case) are interpreted in a caller-supplied default time zone;
timestamps that carry their own offset keep it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Callable, Dict, Iterable, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .errors import LogTimelineError

#: Lines inspected per file when auto-detecting its timestamp format.
SAMPLE_SIZE = 400

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

_TIME = r"(?P<hour>\d{2}):(?P<minute>\d{2}):(?P<second>\d{2})"
_FRACTION = r"(?:[.,](?P<frac>\d{1,9}))?"
_OFFSET = r"(?P<tz>Z|[+-]\d{2}:?\d{2})?"
# A timestamp that runs straight into another digit or colon is not a timestamp.
_NOT_MID_NUMBER = r"(?![\d:])"
# An optional "[" before the timestamp; the named group lets the caller
# tell the prefix apart from the timestamp itself.
_BRACKET = r"(?P<prefix>\[?)"
# Access logs put "host ident user [" in front of the bracketed time.
_CLF_PREFIX = r"(?P<prefix>(?:(?:\S+[ \t]+){3})?\[?)"


@dataclass(frozen=True)
class Stamp:
    """A timestamp parsed from a line.

    ``start`` and ``end`` bound the timestamp text, so the message is what
    sits around them.
    """

    dt: datetime
    start: int
    end: int


@dataclass(frozen=True)
class TimestampFormat:
    name: str
    description: str
    pattern: re.Pattern
    # Custom parser for formats that are not one regex at the start of the
    # line (JSON-lines); called as parse_fn(line, default_tz, reference).
    parse_fn: Optional[Callable[[str, tzinfo, datetime], Optional["Stamp"]]] = None

    def match(self, line: str) -> Optional[re.Match]:
        # Indented lines continue the previous entry; they never start one.
        if not line or line[0] in " \t":
            return None
        return self.pattern.match(line)

    def parse(
        self,
        line: str,
        default_tz: tzinfo,
        reference: datetime,
        year_cache: Optional[Dict[Tuple[int, int], int]] = None,
    ) -> Optional[Stamp]:
        """The stamp at the start of ``line``, or ``None`` if there is none.

        ``default_tz`` is used for timestamps written without an offset and
        ``reference`` (an aware datetime, normally the file's modification
        time) supplies the year for year-less syslog stamps.
        """
        if self.parse_fn is not None:
            try:
                return self.parse_fn(line, default_tz, reference)
            except (ValueError, KeyError, OverflowError, OSError):
                return None
        found = self.match(line)
        if found is None:
            return None
        try:
            dt = _to_datetime(self.name, found.groupdict(), default_tz, reference, year_cache or {})
        except (ValueError, KeyError, OverflowError, OSError):
            return None
        return Stamp(dt, found.end("prefix"), found.end())


#: Supported formats, in the order ties are broken during auto-detection.
FORMATS: Tuple[TimestampFormat, ...] = (
    TimestampFormat(
        "iso8601",
        "2026-12-19T14:03:10.123+02:00",
        re.compile(
            _BRACKET + r"(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})[T ]"
            + _TIME + _FRACTION + _OFFSET + _NOT_MID_NUMBER
        ),
    ),
    TimestampFormat(
        "clf",
        "19/Dec/2026:14:03:10 +0200",
        re.compile(
            _CLF_PREFIX + r"(?P<day>\d{1,2})/(?P<month>[A-Za-z]{3})/(?P<year>\d{4}):"
            + _TIME + _FRACTION + r"(?:[ \t]*(?P<tz>[+-]\d{4}))?" + _NOT_MID_NUMBER
        ),
    ),
    TimestampFormat(
        "syslog_year",
        "Dec 19 2026 14:03:10",
        re.compile(
            _BRACKET + r"(?P<month>[A-Za-z]{3})[ \t]+(?P<day>\d{1,2})[ \t]+(?P<year>\d{4})[ \t]+"
            + _TIME + _FRACTION + r"(?:[ \t]*(?P<tz>Z|[+-]\d{4}))?" + _NOT_MID_NUMBER
        ),
    ),
    TimestampFormat(
        "syslog",
        "Dec 19 14:03:10 (year inferred)",
        re.compile(
            _BRACKET + r"(?P<month>[A-Za-z]{3})[ \t]+(?P<day>\d{1,2})[ \t]+"
            + _TIME + _FRACTION + _NOT_MID_NUMBER
        ),
    ),
    TimestampFormat(
        "slash_date",
        "2026/12/19 14:03:10",
        re.compile(
            _BRACKET + r"(?P<year>\d{4})/(?P<month>\d{2})/(?P<day>\d{2})[T ]"
            + _TIME + _FRACTION + _OFFSET + _NOT_MID_NUMBER
        ),
    ),
    TimestampFormat(
        "epoch",
        "1766148190.123",
        re.compile(_BRACKET + r"(?:(?P<secs>\d{10})" + _FRACTION + r"|(?P<millis>\d{13}))(?!\d)"),
    ),
)

FORMATS_BY_NAME = {fmt.name: fmt for fmt in FORMATS}


def get_format(name: str) -> TimestampFormat:
    return FORMATS_BY_NAME[name]


def _month(token: str) -> int:
    return _MONTHS[token.lower()]


def fraction_to_micros(digits: str) -> int:
    """``"123456789"`` -> 123456: extra precision is cut, missing digits are padded."""
    return int((digits + "000000")[:6])


def offset_zone(token: str) -> tzinfo:
    """``Z``, ``+02:00`` or ``-0500`` -> a fixed-offset zone named after the token."""
    if token.upper() == "Z":
        return timezone.utc
    sign = -1 if token[0] == "-" else 1
    digits = token[1:].replace(":", "")
    delta = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    if abs(delta) >= timedelta(days=1):
        raise ValueError(f"UTC offset out of range: {token}")
    return timezone(sign * delta, token)


def _infer_year(
    month: int,
    day: int,
    default_tz: tzinfo,
    reference: datetime,
    cache: Dict[Tuple[int, int], int],
) -> int:
    """The year of a year-less syslog stamp: the most recent such date that is
    not after ``reference`` (plus a day of slack for clock skew)."""
    key = (month, day)
    if key not in cache:
        best: Optional[datetime] = None
        for year in (reference.year - 1, reference.year, reference.year + 1):
            try:
                candidate = datetime(year, month, day, tzinfo=default_tz)
            except ValueError:  # 29 February in a non-leap year
                continue
            if candidate <= reference + timedelta(days=1) and (best is None or candidate > best):
                best = candidate
        cache[key] = best.year if best else reference.year
    return cache[key]


def _to_datetime(
    name: str,
    groups: Dict[str, Optional[str]],
    default_tz: tzinfo,
    reference: datetime,
    year_cache: Dict[Tuple[int, int], int],
) -> datetime:
    """Build the aware datetime described by a format's named groups."""
    if name == "epoch":
        if groups["millis"] is not None:
            millis = int(groups["millis"])
            base = datetime.fromtimestamp(millis // 1000, tz=timezone.utc)
            return base + timedelta(milliseconds=millis % 1000)
        base = datetime.fromtimestamp(int(groups["secs"]), tz=timezone.utc)
        return base + timedelta(
            microseconds=fraction_to_micros(groups["frac"]) if groups["frac"] else 0
        )
    micros = fraction_to_micros(groups["frac"]) if groups["frac"] else 0
    if name in ("iso8601", "slash_date"):
        year, month, day = int(groups["year"]), int(groups["month"]), int(groups["day"])
    elif name == "clf":
        year, month, day = int(groups["year"]), _month(groups["month"]), int(groups["day"])
    else:  # syslog, syslog_year
        month, day = _month(groups["month"]), int(groups["day"])
        if groups.get("year"):
            year = int(groups["year"])
        else:
            year = _infer_year(month, day, default_tz, reference, year_cache)
    naive = datetime(
        year, month, day,
        int(groups["hour"]), int(groups["minute"]), int(groups["second"]),
        micros,
    )
    return naive.replace(tzinfo=offset_zone(groups["tz"]) if groups.get("tz") else default_tz)


#: JSON fields checked, in order, for a timestamp in a JSON-lines record.
JSON_KEYS: Tuple[str, ...] = (
    "time", "timestamp", "@timestamp", "ts", "asctime", "datetime", "date", "epoch", "eventTime",
)
#: An epoch value at least this large is milliseconds (1e11 ms is 1973).
_JSON_EPOCH_MILLIS = 10**11


def _json_time(value: object, default_tz: tzinfo) -> Optional[datetime]:
    """A JSON timestamp value -- epoch seconds/millis or an ISO-8601 string."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            seconds = value / 1000 if abs(value) >= _JSON_EPOCH_MILLIS else value
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        except (ValueError, OverflowError, OSError):
            return None
    if not isinstance(value, str):
        return None
    text = value.strip()
    if text.isdigit():
        return _json_time(int(text), default_tz)
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text.replace(",", "."))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=default_tz)
    return parsed


def _json_stamp(
    line: str,
    default_tz: tzinfo,
    reference: datetime,
    field: Optional[str] = None,
) -> Optional[Stamp]:
    """The timestamp of a JSON-lines record, or ``None``.

    The record itself is the message, so the returned Stamp bounds nothing
    (start == end == 0), which ``_message_after`` renders as the whole line.
    """
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not isinstance(record, dict):
        return None
    for name in (field,) if field else JSON_KEYS:
        parsed = _json_time(record[name], default_tz) if name in record else None
        if parsed is not None:
            return Stamp(parsed, 0, 0)
    return None


def json_format(field: Optional[str] = None) -> TimestampFormat:
    """A format for JSON-lines logs, such as pino, Winston or CloudWatch exports.

    Without ``field`` the timestamp field is recognised per record among the
    common names in ``JSON_KEYS``.
    """
    return TimestampFormat(
        "json" if field is None else f"json:{field}",
        "one JSON object per line; timestamp from "
        + (f'the "{field}" field' if field else "a recognised time field"),
        re.compile(r"\{"),
        parse_fn=lambda line, tz, ref, field=field: _json_stamp(line, tz, ref, field),
    )


def detect_format(
    lines: Iterable[str], json_field: Optional[str] = None
) -> Optional[Tuple[TimestampFormat, int, int]]:
    """Pick the format that matches the most of ``lines``.

    Returns ``(format, matching lines, non-empty lines seen)``, or ``None``
    when no format matches anything.  JSON-lines records (a line that parses
    as an object carrying a timestamp) count as one more candidate format and
    win when they outnumber every regex format.
    """
    hits = [0] * len(FORMATS)
    json_hits = 0
    sampled = 0
    now = datetime.now(timezone.utc)
    for line in lines:
        if not line.strip():
            continue
        sampled += 1
        if line[0] == "{":
            if _json_stamp(line, timezone.utc, now, json_field) is not None:
                json_hits += 1
                continue  # a "{" line cannot also match a line-start regex
        for index, fmt in enumerate(FORMATS):
            if fmt.match(line):
                hits[index] += 1
    best = max(range(len(FORMATS)), key=lambda index: hits[index])
    if json_hits > hits[best]:
        return json_format(json_field), json_hits, sampled
    if hits[best] == 0:
        return None
    return FORMATS[best], hits[best], sampled


_FIXED_OFFSET = re.compile(
    r"(?:UTC|GMT)?(?P<sign>[+-])(?P<hours>\d{1,2})(?::?(?P<minutes>\d{2}))?", re.IGNORECASE
)


def resolve_zone(spec: str, option: str = "--tz") -> tzinfo:
    """Turn a zone spec into a ``tzinfo``.

    Accepted: ``UTC``, ``local``, fixed offsets such as ``+02:00`` / ``-0500``,
    and IANA names such as ``Europe/Copenhagen`` when zone data is available.
    """
    text = spec.strip()
    if text.upper() in ("UTC", "GMT", "Z"):
        return timezone.utc
    if text.lower() == "local":
        # This machine's *current* offset as a fixed-offset zone (named
        # "UTC+01:00" rather than by a localised OS name), not a full zone
        # history: see "Limitations" in the README.
        offset = datetime.now().astimezone().utcoffset() or timedelta(0)
        return timezone(offset)
    fixed = _FIXED_OFFSET.fullmatch(text)
    if fixed:
        hours, minutes = int(fixed["hours"]), int(fixed["minutes"] or 0)
        if hours > 23 or minutes > 59:
            raise LogTimelineError(f"{option}: UTC offset out of range: {spec!r}")
        sign = 1 if fixed["sign"] == "+" else -1
        canonical = f"{fixed['sign']}{hours:02d}:{minutes:02d}"
        return timezone(sign * timedelta(hours=hours, minutes=minutes), canonical)
    try:
        return ZoneInfo(text)
    except (ZoneInfoNotFoundError, KeyError, ValueError) as exc:
        raise LogTimelineError(
            f"{option}: unknown or unavailable time zone {spec!r}. Use 'local', 'UTC', a fixed "
            "offset such as '+02:00', or an IANA name (IANA names need the 'tzdata' package on Windows)."
        ) from exc
