# SPDX-License-Identifier: LicenseRef-Continuum-Proprietary
# Copyright (c) 2026 the Continuum copyright holder. All rights reserved.
"""When a workflow runs: plain local times, no cron syntax.

``{"every": "hour" | "day" | "weekday" | "week", "at": "HH:MM", "day": 0-6}`` (Monday is 0).
Times are the computer's own, so "09:00" stays nine o'clock when the clocks change."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from continuum.core.errors import SpecValidationError

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def validate(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("every") not in ("hour", "day", "weekday", "week"):
        raise SpecValidationError("a schedule runs every hour, day, weekday or week")
    at = str(value.get("at") or "09:00")
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", at):
        raise SpecValidationError("the time must look like 09:00")
    out: dict[str, Any] = {"every": value["every"], "at": at}
    if value["every"] == "week":
        day = value.get("day", 0)
        if not isinstance(day, int) or not 0 <= day <= 6:
            raise SpecValidationError("the day must be 0 (Monday) to 6 (Sunday)")
        out["day"] = day
    return out


def next_due(schedule: dict[str, Any], after: datetime, zone: tzinfo | None = None) -> datetime:
    """The first occurrence strictly after ``after`` (aware), in UTC. ``zone``: the
    computer's time zone unless a test names one."""
    hour, minute = (int(x) for x in schedule["at"].split(":"))
    if schedule["every"] == "hour":
        found = after.astimezone(UTC).replace(minute=minute, second=0, microsecond=0)
        return found if found > after else found + timedelta(hours=1)
    today = after.astimezone(zone).date()
    for ahead in range(9):
        day = today + timedelta(days=ahead)
        if (schedule["every"] == "weekday" and day.weekday() > 4) or (
                schedule["every"] == "week" and day.weekday() != schedule["day"]):
            continue
        local = datetime(day.year, day.month, day.day, hour, minute)
        # a naive time takes the computer's own offset for that very day
        found = (local.replace(tzinfo=zone) if zone else local.astimezone()).astimezone(UTC)
        if found > after:
            return found
    raise AssertionError("every schedule occurs within nine days")


def describe(schedule: dict[str, Any]) -> str:
    match schedule["every"]:
        case "hour":
            return f"every hour at :{schedule['at'][3:]}"
        case "week":
            return f"every {DAYS[schedule['day']]} at {schedule['at']}"
        case every:
            return f"every {every} at {schedule['at']}"
