"""Exchange rates. The shop keeps its books in euros; an order may be paid in another
currency, converted at the rate of the order's day.

`data/rates.csv` holds one line per rate change: `day,currency,per_euro` (how many
units of the currency one euro buys). A rate holds from its day until the next change
of that currency, so the rate of a day is the latest one published on or before it.
Rates are published before the shop opens: on the day of a change, the new rate
already applies.
"""

from __future__ import annotations

import bisect
import csv
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from orderdesk.money import money, parse

BASE = "EUR"
DATA = Path(__file__).parent / "data" / "rates.csv"


class RateError(LookupError):
    """No rate for a currency on a day."""


@dataclass
class RateTable:
    """Rate changes per currency, sorted by day."""

    days: dict[str, list[date]] = field(default_factory=dict)
    rates: dict[str, list[Decimal]] = field(default_factory=dict)

    def add(self, day: date, currency: str, per_euro: Decimal) -> None:
        if per_euro <= 0:
            raise RateError(f"{currency} on {day}: a rate must be positive")
        days = self.days.setdefault(currency, [])
        rates = self.rates.setdefault(currency, [])
        at = bisect.bisect_left(days, day)
        if at < len(days) and days[at] == day:
            rates[at] = per_euro  # a correction of that day's rate
            return
        days.insert(at, day)
        rates.insert(at, per_euro)

    def currencies(self) -> list[str]:
        return sorted([BASE, *self.days])

    def rate_on(self, currency: str, day: date) -> Decimal:
        """Units of `currency` per euro on `day`: the latest change on or before it."""
        if currency == BASE:
            return Decimal(1)
        days = self.days.get(currency)
        if not days:
            raise RateError(f"no rates for {currency}")
        at = bisect.bisect_right(days, day) - 1
        if at < 0:
            raise RateError(f"no {currency} rate on or before {day}")
        return self.rates[currency][at]

    def to_euros(self, amount: Decimal, currency: str, day: date) -> Decimal:
        """An amount in `currency` in euros on `day`, rounded to cents."""
        return money(amount / self.rate_on(currency, day))

    def from_euros(self, amount: Decimal, currency: str, day: date) -> Decimal:
        """An amount in euros in `currency` on `day`, rounded to cents."""
        return money(amount * self.rate_on(currency, day))

    def changes(self, currency: str) -> list[tuple[date, Decimal]]:
        return list(zip(self.days.get(currency, []), self.rates.get(currency, []), strict=True))


def load(path: Path = DATA) -> RateTable:
    table = RateTable()
    with path.open(newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            table.add(date.fromisoformat(row["day"]), row["currency"].strip().upper(), parse(row["per_euro"]))
    return table
