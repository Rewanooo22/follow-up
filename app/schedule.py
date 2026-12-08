"""Reminder timing. C4, C5, C6, C15 are CONFIRMED. Timezone and holidays are UNRESOLVED (D27)."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config


def _tz() -> ZoneInfo:
    return ZoneInfo(config.UNRESOLVED.TIMEZONE)


def _is_send_day(d, holidays) -> bool:
    return d.weekday() in config.CONFIRMED.SEND_WEEKDAYS and d.isoformat() not in holidays


def due_time(timer_start_utc: datetime) -> datetime:
    """C6: 48 calendar hours, not working time."""
    return timer_start_utc + timedelta(hours=config.CONFIRMED.FOLLOWUP_INTERVAL_HOURS)


def next_send_time(due_utc: datetime, holidays: tuple | None = None) -> datetime:
    """C15: if due outside Sun-Thu 09:00-17:00, delay to the start of the next permitted window.
    A time inside the window is returned unchanged. 17:00 sharp is outside (window is [09:00, 17:00))."""
    holidays = config.UNRESOLVED.HOLIDAYS if holidays is None else holidays
    tz = _tz()
    local = due_utc.astimezone(tz)
    start_h, end_h = config.CONFIRMED.SEND_START_HOUR, config.CONFIRMED.SEND_END_HOUR
    day = local.date()
    if _is_send_day(day, holidays):
        if start_h <= local.hour + local.minute / 60 + local.second / 3600 < end_h:
            return due_utc
        if local.hour < start_h:
            return datetime(day.year, day.month, day.day, start_h, tzinfo=tz).astimezone(timezone.utc)
    for _ in range(400):
        day = day + timedelta(days=1)
        if _is_send_day(day, holidays):
            return datetime(day.year, day.month, day.day, start_h, tzinfo=tz).astimezone(timezone.utc)
    raise RuntimeError("no permitted sending day found in 400 days; check the holiday list")


def default_deadline_time(date_only, hour: int | None = None) -> datetime:
    """C8: a date-only deadline defaults to 09:00 (timezone UNRESOLVED, D27)."""
    hour = config.CONFIRMED.DATE_ONLY_DEADLINE_HOUR if hour is None else hour
    return datetime(date_only.year, date_only.month, date_only.day, hour, tzinfo=_tz()).astimezone(timezone.utc)
