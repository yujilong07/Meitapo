"""Bookings in memory: conflicts, credits, cancel, check-in, no-shows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from deskflow.rules import BookingError, Resource, check_interval, price, refund

ACTIVE = ("confirmed", "checked_in")
WINDOW = timedelta(minutes=15)


@dataclass
class Booking:
    id: int
    user: str
    resource: str
    start: datetime
    end: datetime
    status: str
    charged: int


class BookingService:
    def __init__(self, resources: list[Resource], credits: dict[str, int]) -> None:
        self.resources = {r.name: r for r in resources}
        self.credits = dict(credits)
        self.bookings: dict[int, Booking] = {}

    def balance(self, user: str) -> int:
        return self.credits.get(user, 0)

    def book(self, user: str, resource_name: str, start: datetime, end: datetime) -> Booking:
        resource = self.resources[resource_name]
        check_interval(resource, start, end)
        for other in self.bookings.values():
            if other.status in ACTIVE and other.start < end and start < other.end:
                if other.resource == resource_name:
                    raise BookingError("conflict")
                if other.user == user:
                    raise BookingError("user_conflict")
        cost = price(resource, start, end)
        if self.balance(user) < cost:
            raise BookingError("credits")
        self.credits[user] = self.balance(user) - cost
        booking = Booking(len(self.bookings) + 1, user, resource_name, start, end, "confirmed", cost)
        self.bookings[booking.id] = booking
        return booking

    def cancel(self, booking_id: int, now: datetime) -> int:
        booking = self.bookings[booking_id]
        if booking.status != "confirmed":
            raise BookingError("state")
        back = refund(booking.charged, booking.start, now)
        booking.status = "cancelled"
        self.credits[booking.user] = self.balance(booking.user) + back
        return back

    def check_in(self, booking_id: int, now: datetime) -> None:
        booking = self.bookings[booking_id]
        if booking.status != "confirmed":
            raise BookingError("state")
        if not booking.start - WINDOW <= now <= booking.start + WINDOW:
            raise BookingError("window")
        booking.status = "checked_in"

    def expire_no_shows(self, now: datetime) -> list[int]:
        gone = [b for b in self.bookings.values() if b.status == "confirmed" and now > b.start + WINDOW]
        for booking in gone:
            booking.status = "no_show"
        return [b.id for b in gone]
