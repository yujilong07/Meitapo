"""Customers: who orders, from which country, and whether as a business.

`data/customers.csv` columns: id, name, country (ISO code), group (retail or
wholesale), vat_id (empty for a private customer). A customer with a VAT id is a
business for tax purposes, whatever its price group: a studio may buy at retail
prices and still be invoiced as a business.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

DATA = Path(__file__).parent / "data" / "customers.csv"
GROUPS = ("retail", "wholesale")


class CustomerError(LookupError):
    """An unknown customer or a bad customer line."""


@dataclass(frozen=True)
class Customer:
    id: str
    name: str
    country: str
    group: str = "retail"
    vat_id: str = ""

    def __post_init__(self) -> None:
        if self.group not in GROUPS:
            raise CustomerError(f"{self.id}: unknown price group {self.group!r}")
        if len(self.country) != 2 or not self.country.isupper():
            raise CustomerError(f"{self.id}: a country is a two-letter code, not {self.country!r}")
        if self.vat_id and not self.vat_id.startswith(self.country[:2]) and self.country != "GR":
            # Greece's VAT ids start with EL; every other country's with its own code.
            raise CustomerError(f"{self.id}: VAT id {self.vat_id} does not belong to {self.country}")

    @property
    def is_business(self) -> bool:
        return bool(self.vat_id)

    @property
    def wholesale(self) -> bool:
        return self.group == "wholesale"


class Customers:
    def __init__(self, customers: list[Customer]) -> None:
        self._by_id = {c.id: c for c in customers}
        if len(self._by_id) != len(customers):
            raise CustomerError("a customer id is listed twice")

    def get(self, customer_id: str) -> Customer:
        customer = self._by_id.get(customer_id)
        if customer is None:
            raise CustomerError(f"unknown customer {customer_id}")
        return customer

    def in_country(self, country: str) -> list[Customer]:
        return sorted((c for c in self._by_id.values() if c.country == country), key=lambda c: c.id)

    def __len__(self) -> int:
        return len(self._by_id)


def load(path: Path = DATA) -> Customers:
    with path.open(newline="", encoding="utf-8") as file:
        return Customers([
            Customer(
                id=row["id"].strip(), name=row["name"].strip(), country=row["country"].strip(),
                group=row["group"].strip(), vat_id=row["vat_id"].strip(),
            )
            for row in csv.DictReader(file)
        ])
