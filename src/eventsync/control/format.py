"""Plain-language wording for times and counts."""

from __future__ import annotations

from datetime import datetime, timedelta

_MINUTE = 60
_HOUR = 3_600
_DAY = 86_400


def plural(count: int, singular: str, plural_form: str | None = None) -> str:
    word = singular if count == 1 else (plural_form or f"{singular}s")
    return f"{count:,} {word}"


def duration(delta: timedelta) -> str:
    """Round to one sensible unit: ``5 hours``, ``2 days``, ``less than a minute``."""
    seconds = abs(delta.total_seconds())
    if seconds < _MINUTE:
        return "less than a minute"
    if seconds < _HOUR:
        return plural(round(seconds / _MINUTE), "minute")
    if seconds < _DAY:
        return plural(round(seconds / _HOUR), "hour")
    return plural(round(seconds / _DAY), "day")


def short_duration(delta: timedelta) -> str:
    """A compact form for table cells: ``40s``, ``12m``, ``2h``."""
    seconds = round(abs(delta.total_seconds()))
    if seconds < _MINUTE:
        return f"{seconds}s"
    if seconds < _HOUR:
        return f"{round(seconds / _MINUTE)}m"
    return f"{round(seconds / _HOUR)}h"


def ago(moment: datetime | None, now: datetime) -> str:
    if moment is None:
        return "never"
    if abs((now - moment).total_seconds()) < _MINUTE:
        return "just now"
    return f"{duration(now - moment)} ago"


def until(moment: datetime | None, now: datetime) -> str:
    """Wording for a future time. Something overdue is about to happen, not in the past."""
    if moment is None or moment <= now:
        return "soon"
    return f"in {duration(moment - now)}"


def _clock(moment: datetime) -> str:
    return moment.strftime("%I:%M %p").lstrip("0")


def when(moment: datetime, now: datetime) -> str:
    """A specific local time: ``3:00 PM``, ``tomorrow at 9:00 AM``, ``Dec 12 at 3:00 PM``."""
    local = moment.astimezone()
    today = now.astimezone().date()
    days = (local.date() - today).days
    if days == 0:
        return _clock(local)
    if days == 1:
        return f"tomorrow at {_clock(local)}"
    if days == -1:
        return f"yesterday at {_clock(local)}"
    day = f"{local.strftime('%b')} {local.day}"
    if local.year != today.year:
        day = f"{day}, {local.year}"
    return f"{day} at {_clock(local)}"


def interval_phrase(delta: timedelta) -> str:
    """``every 6 hours``, ``every day``."""
    seconds = int(delta.total_seconds())
    for size, unit in ((_DAY, "day"), (_HOUR, "hour"), (_MINUTE, "minute")):
        if seconds % size == 0:
            count = seconds // size
            return f"every {unit}" if count == 1 else f"every {count} {unit}s"
    return f"every {seconds} seconds"


def write_estimate(count: int, writes_per_second: float) -> str:
    return duration(timedelta(seconds=count / writes_per_second))
