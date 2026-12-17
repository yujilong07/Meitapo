"""Pure rules: opening hours, slots, durations, prices, refunds."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

ROME = ZoneInfo("Europe/Rome")
SLOT = timedelta(minutes=30)


class BookingError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Resource:
    name: str
    kind: str  # "desk" or "room"
    capacity: int = 1


def local(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise BookingError("naive")
    return moment.astimezone(ROME)


def check_interval(resource: Resource, start: datetime, end: datetime) -> None:
    begin, finish = local(start), local(end)
    if end <= start:
        raise BookingError("duration")
    if begin.date() != finish.date() or begin.weekday() >= 5:
        raise BookingError("closed")
    if begin.time() < time(8) or finish.time() > time(20):
        raise BookingError("closed")
    for moment in (begin, finish):
        if moment.minute % 30 or moment.second or moment.microsecond:
            raise BookingError("unaligned")
    if resource.kind == "desk":
        if (begin.time(), finish.time()) not in {(time(8), time(14)), (time(14), time(20)), (time(8), time(20))}:
            raise BookingError("duration")
    elif not SLOT <= end - start <= timedelta(hours=4):
        raise BookingError("duration")


def price(resource: Resource, start: datetime, end: datetime) -> int:
    if resource.kind == "desk":
        return 2 if end - start == timedelta(hours=12) else 1
    slots = (end - start) // SLOT
    return slots * (2 if resource.capacity > 6 else 1)


def refund(charged: int, start: datetime, now: datetime) -> int:
    left = start - now
    if left > timedelta(hours=24):
        return charged
    if left >= timedelta(hours=2):
        return charged // 2
    return 0
