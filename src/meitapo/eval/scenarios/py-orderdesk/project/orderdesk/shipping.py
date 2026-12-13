"""Shipping: what delivering an order costs, before VAT.

Each country belongs to a zone (`data/zones.csv`); each zone has weight brackets
(`data/shipping.csv`: zone, up_to_g, price, free_from). An order ships at the price of
the first bracket its weight fits in. A zone with `free_from` ships free when the
order's goods cost at least that much after every discount (VAT excluded). Digital
products weigh nothing; an order of only digital products is not shipped at all.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from orderdesk.money import ZERO, money

DATA = Path(__file__).parent / "data"


class ShippingError(LookupError):
    """A country the shop does not deliver to, or an order too heavy to ship."""


@dataclass(frozen=True)
class Bracket:
    up_to_g: int
    price: Decimal
    free_from: Decimal | None


@dataclass(frozen=True)
class Quote:
    zone: str
    weight_g: int
    price: Decimal  # VAT excluded
    free: bool = False

    @property
    def shipped(self) -> bool:
        return self.weight_g > 0


class Rates:
    def __init__(self, zones: dict[str, str], brackets: dict[str, list[Bracket]]) -> None:
        self.zones = zones
        self.brackets = {zone: sorted(items, key=lambda b: b.up_to_g) for zone, items in brackets.items()}

    def zone(self, country: str) -> str:
        zone = self.zones.get(country)
        if zone is None or zone not in self.brackets:
            raise ShippingError(f"the shop does not deliver to {country}")
        return zone

    def quote(self, country: str, weight_g: int, goods: Decimal) -> Quote:
        """Shipping for `weight_g` grams to `country`, when the goods cost `goods` after discounts."""
        zone = self.zone(country)
        if weight_g <= 0:
            return Quote(zone=zone, weight_g=0, price=ZERO)
        for bracket in self.brackets[zone]:
            if weight_g <= bracket.up_to_g:
                if bracket.free_from is not None and goods >= bracket.free_from:
                    return Quote(zone=zone, weight_g=weight_g, price=ZERO, free=True)
                return Quote(zone=zone, weight_g=weight_g, price=bracket.price)
        heaviest = self.brackets[zone][-1].up_to_g
        raise ShippingError(f"{weight_g} g is over the {heaviest} g a parcel to {country} may weigh")


def load(folder: Path = DATA) -> Rates:
    with (folder / "zones.csv").open(newline="", encoding="utf-8") as file:
        zones = {row["country"].strip(): row["zone"].strip() for row in csv.DictReader(file)}
    brackets: dict[str, list[Bracket]] = {}
    with (folder / "shipping.csv").open(newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            free = row["free_from"].strip()
            brackets.setdefault(row["zone"].strip(), []).append(
                Bracket(int(row["up_to_g"]), money(row["price"]), money(free) if free else None)
            )
    return Rates(zones, brackets)
