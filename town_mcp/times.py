"""Dates in, Eastern time out. The server compares and stores in UTC."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from mcp.server.mcpserver.exceptions import ToolError

EASTERN = ZoneInfo("America/New_York")


def parse(value: str, *, end: bool = False) -> datetime:
    """Read a date or a date and time. No offset means Eastern. A bare end date includes that whole day."""
    text = value.strip()
    try:
        if len(text) == 10:
            day = date.fromisoformat(text)
            if end:
                day += timedelta(days=1)
            return datetime(day.year, day.month, day.day, tzinfo=EASTERN).astimezone(timezone.utc)
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, OverflowError) as error:
        raise ToolError(f"'{value}' is not a date. Use 2026-12-25 or 2026-12-25T14:00.") from error
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=EASTERN)
    return moment.astimezone(timezone.utc)


def window(start: str, end: str, max_days: int) -> tuple[datetime, datetime]:
    first, last = parse(start), parse(end, end=True)
    if last <= first:
        raise ToolError("The end must be after the start.")
    # An hour of slack lets a whole-day window cross the autumn clock change.
    if last - first > timedelta(days=max_days, hours=1):
        raise ToolError(f"This question covers too long a period. The limit is {max_days} days. Ask in parts.")
    return first, last


def utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def eastern(moment: datetime) -> str:
    return moment.astimezone(EASTERN).isoformat(timespec="minutes")
