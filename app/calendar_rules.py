"""Business days, US holidays and the sending window, all in Eastern time."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
OPEN, CLOSE = 9, 17  # emails go out 9am to 5pm Eastern


def _nth(year, month, weekday, n):
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last(year, month, weekday):
    d = date(year, month + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d):
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


def holidays(year: int) -> set[date]:
    thanksgiving = _nth(year, 11, 3, 4)
    return {_observed(date(year, 1, 1)), _nth(year, 1, 0, 3), _nth(year, 2, 0, 3), _last(year, 5, 0),
            _observed(date(year, 6, 19)), _observed(date(year, 7, 4)), _nth(year, 9, 0, 1), thanksgiving,
            thanksgiving + timedelta(days=1), _observed(date(year, 12, 25)), _observed(date(year + 1, 1, 1))}


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and d not in holidays(d.year)


def add_business_days(d: date, n: int) -> date:
    while n > 0:
        d += timedelta(days=1)
        if is_business_day(d):
            n -= 1
    return d


def in_window(now: datetime) -> bool:
    local = now.astimezone(ET)
    return is_business_day(local.date()) and OPEN <= local.hour < CLOSE


def due_after(sent_at: datetime, business_days: int, seed: int = 0) -> datetime:
    """When the next step is due: N business days later, at a time of day that varies per contact so
    sends are spread through the window instead of bunching at 9am."""
    day = add_business_days(sent_at.astimezone(ET).date(), business_days)
    minutes = (seed * 37) % ((CLOSE - OPEN) * 60 - 30)
    return (datetime.combine(day, time(OPEN), ET) + timedelta(minutes=minutes)).astimezone(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; treat them as UTC so comparisons work on both databases."""
    return dt.replace(tzinfo=timezone.utc) if dt and dt.tzinfo is None else dt
