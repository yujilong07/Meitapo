"""VAT: which rate a line of an invoice carries.

The shop is in Italy (SELLER_COUNTRY) and sells across the EU under the one-stop shop:
- a private customer in an EU country pays that country's rate for the product's VAT
  class (`data/vat.csv` lists the EU countries the shop delivers to);
- a business in another EU country (it has a VAT id) pays no VAT: the customer
  accounts for it (reverse charge), and the invoice says so;
- a business in Italy is invoiced like any Italian customer, with Italian VAT;
- outside the EU, nothing: the goods are exported.
Shipping carries the standard rate of the same country, under the same rules.

Each line's VAT is rounded to cents on its own (`line_vat`); an invoice's VAT is the
sum of its lines', and a VAT report adds up the same line amounts.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from orderdesk.customers import Customer
from orderdesk.money import ZERO, money, parse, percent_of

DATA = Path(__file__).parent / "data" / "vat.csv"
SELLER_COUNTRY = "IT"
SHIPPING_CLASS = "standard"


class TaxError(LookupError):
    """No rate for a country and class the shop delivers to."""


@dataclass(frozen=True)
class Treatment:
    """How an invoice to a customer is taxed."""

    country: str  # whose rates apply ("" when none do)
    reverse_charge: bool = False
    export: bool = False

    @property
    def taxed(self) -> bool:
        return not (self.reverse_charge or self.export)

    def note(self) -> str:
        """The line an invoice prints about its VAT, if any."""
        if self.reverse_charge:
            return "Reverse charge: VAT to be accounted for by the recipient."
        if self.export:
            return "Export outside the EU: no VAT charged."
        return ""


class VatTable:
    def __init__(self, rates: dict[tuple[str, str], Decimal]) -> None:
        self._rates = rates
        self.countries = sorted({country for country, _ in rates})

    def in_eu(self, country: str) -> bool:
        return country in self.countries

    def rate(self, country: str, vat_class: str) -> Decimal:
        try:
            return self._rates[(country, vat_class)]
        except KeyError:
            raise TaxError(f"no VAT rate for {vat_class} goods in {country}") from None

    def treatment(self, customer: Customer) -> Treatment:
        if not self.in_eu(customer.country):
            return Treatment(country="", export=True)
        if customer.is_business and customer.country != SELLER_COUNTRY:
            return Treatment(country=customer.country, reverse_charge=True)
        return Treatment(country=customer.country)

    def line_rate(self, treatment: Treatment, vat_class: str) -> Decimal:
        """The percent a line of this class carries under this treatment."""
        if not treatment.taxed:
            return ZERO
        return self.rate(treatment.country, vat_class)


def line_vat(net: Decimal, rate: Decimal) -> Decimal:
    """The VAT of one invoice line, rounded to cents."""
    return money(percent_of(net, rate))


def load(path: Path = DATA) -> VatTable:
    rates: dict[tuple[str, str], Decimal] = {}
    with path.open(newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            rates[(row["country"].strip(), row["vat_class"].strip())] = parse(row["rate"])
    return VatTable(rates)
