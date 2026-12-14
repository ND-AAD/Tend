"""Use the pinned Attedra grammar and exact half-open intervals (§4.2.1, §4.2.5)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from math import floor

from attedra_ref import instants as engine


def interval(instant: str) -> engine.Instant:
    result = engine.parse_instant(instant)
    if result is None:
        raise ValueError(f"not an Attedra instant: {instant!r}")
    return result


def parse(instant: str) -> tuple[datetime, datetime]:
    """UTC datetimes for calendar calculations, limited to Python's microsecond precision."""
    i = interval(instant)
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (epoch + timedelta(microseconds=floor(i.start * 1_000_000)),
            epoch + timedelta(microseconds=floor(i.end * 1_000_000)))


def sort_key(instant: str) -> tuple[Fraction, Fraction]:
    """Compare the exact intervals. Equivalent offsets tie and replay then orders by id."""
    i = interval(instant)
    return i.start, i.end


def offset_of(instant: str) -> str:
    interval(instant)
    return "Z" if instant.endswith("Z") else instant[-6:]


def local_date(instant: str) -> date:
    interval(instant)
    return date.fromisoformat(instant[:10])


def from_provider(text: str) -> str:
    """Keep the sender's precision and offset, spelling UTC Z as +00:00 as in old ledgers."""
    interval(text)
    return text[:-1] + "+00:00" if text.endswith("Z") else text


def from_datetime(dt: datetime) -> str:
    """Second precision for locally generated commands."""
    if dt.utcoffset() is None:
        raise ValueError("naive datetime")
    return interval(dt.isoformat(timespec="seconds")).text


def add_hours(instant: str, hours: int) -> str:
    """Shift a fixed-offset time without rounding a fractional second in a hold or pack."""
    text = from_provider(instant)
    if interval(text).precision == "date":
        text = text[:10] + "T00:00:00" + text[10:]
    hour = datetime.fromisoformat(text[:13]) + timedelta(hours=hours)
    return hour.isoformat(timespec="hours") + text[13:]


def after(a: str, b: str) -> bool:
    """Only a definite 'after' qualifies. Overlapping, ambiguous times do not."""
    return engine.after(interval(a), interval(b)) is True


def at_or_after(a: str, b: str) -> bool:
    """Definite freshness compares the starts of the intervals, independent of precision."""
    return engine.at_or_after(interval(a), interval(b)) is True
