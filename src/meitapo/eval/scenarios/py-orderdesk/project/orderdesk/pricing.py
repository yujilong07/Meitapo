"""Prices: what a customer pays for a line before tax, and what a promotion code takes off.

A unit price starts at the list price (euros, VAT excluded). Wholesale customers get
WHOLESALE_OFF percent off it; a line of BREAKS[n] units or more gets that percent off
too, after the wholesale price. The unit price is then rounded to cents, and a line
costs its unit price times its quantity.

A promotion code (`data/promotions.csv`) applies to one order:
- percent: that percent off every line of its category (every line without one),
  each line's discount rounded to cents;
- fixed: that amount off the lines of its category (all lines without one), spread
  over them in proportion to their amounts (money.allocate), never more than they cost;
- bundle: in its category, every `value`-th unit of a line is free (3 for 2).
A code holds from valid_from to valid_to, both days included, and only for orders
whose goods (after customer prices, before the code) cost at least min_order.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path

from orderdesk.catalog import Product
from orderdesk.customers import Customer
from orderdesk.money import ZERO, allocate, apply_percent_off, money, parse, percent_of

DATA = Path(__file__).parent / "data" / "promotions.csv"
WHOLESALE_OFF = Decimal(15)
BREAKS = ((50, Decimal(10)), (10, Decimal(5)))  # (units at least, percent off), largest first
KINDS = ("percent", "fixed", "bundle")


class PromotionError(ValueError):
    """A code that does not exist or does not apply to this order."""


@dataclass(frozen=True)
class Promotion:
    code: str
    kind: str
    category: str  # "" for every category
    value: Decimal  # percent, euros, or the bundle size
    valid_from: date
    valid_to: date
    min_order: Decimal = ZERO

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise PromotionError(f"{self.code}: unknown kind {self.kind!r}")
        if self.valid_to < self.valid_from:
            raise PromotionError(f"{self.code}: ends before it starts")
        if self.kind == "bundle" and (self.value != int(self.value) or self.value < 2):
            raise PromotionError(f"{self.code}: a bundle is a whole number of units, at least 2")

    def covers(self, product: Product) -> bool:
        return not self.category or product.category == self.category

    def holds_on(self, day: date) -> bool:
        return self.valid_from <= day <= self.valid_to


@dataclass(frozen=True)
class PricedLine:
    product: Product
    quantity: int
    unit_price: Decimal  # after the customer's discounts, in cents
    amount: Decimal  # unit price x quantity
    discount: Decimal = ZERO  # what the promotion code takes off this line

    @property
    def net(self) -> Decimal:
        return self.amount - self.discount


def unit_price(product: Product, customer: Customer, quantity: int) -> Decimal:
    """The unit price for this customer at this quantity, rounded to cents."""
    if quantity <= 0:
        raise ValueError(f"{product.sku}: a quantity must be positive")
    price = product.price
    if customer.wholesale:
        price = apply_percent_off(price, WHOLESALE_OFF)
    for units, off in BREAKS:
        if quantity >= units:
            price = apply_percent_off(price, off)
            break
    return money(price)


def price_lines(items: list[tuple[Product, int]], customer: Customer) -> list[PricedLine]:
    lines = []
    for product, quantity in items:
        unit = unit_price(product, customer, quantity)
        lines.append(PricedLine(product, quantity, unit, unit * quantity))
    return lines


def apply_code(lines: list[PricedLine], promotion: Promotion | None, day: date) -> list[PricedLine]:
    """The lines with the code's discounts. PromotionError if it does not apply."""
    if promotion is None:
        return lines
    if not promotion.holds_on(day):
        raise PromotionError(f"{promotion.code} is not valid on {day}")
    goods = sum((line.amount for line in lines), ZERO)
    if goods < promotion.min_order:
        raise PromotionError(f"{promotion.code} needs an order of at least {promotion.min_order}")
    covered = [i for i, line in enumerate(lines) if promotion.covers(line.product)]
    if not covered:
        raise PromotionError(f"{promotion.code} applies to none of these products")
    discounts = [ZERO] * len(lines)
    if promotion.kind == "percent":
        for i in covered:
            discounts[i] = money(percent_of(lines[i].amount, promotion.value))
    elif promotion.kind == "fixed":
        base = sum((lines[i].amount for i in covered), ZERO)
        off = min(promotion.value, base)
        for i, part in zip(covered, allocate(off, [lines[i].amount for i in covered]), strict=True):
            discounts[i] = part
    else:
        size = int(promotion.value)
        for i in covered:
            discounts[i] = lines[i].unit_price * (lines[i].quantity // size)
    return [
        PricedLine(line.product, line.quantity, line.unit_price, line.amount, discount)
        for line, discount in zip(lines, discounts, strict=True)
    ]


class Promotions:
    def __init__(self, promotions: list[Promotion]) -> None:
        self._by_code = {p.code: p for p in promotions}

    def get(self, code: str) -> Promotion:
        promotion = self._by_code.get(code.strip().upper())
        if promotion is None:
            raise PromotionError(f"unknown code {code}")
        return promotion

    def valid_on(self, day: date) -> list[Promotion]:
        return sorted((p for p in self._by_code.values() if p.holds_on(day)), key=lambda p: p.code)


def load(path: Path = DATA) -> Promotions:
    with path.open(newline="", encoding="utf-8") as file:
        return Promotions([
            Promotion(
                code=row["code"].strip().upper(), kind=row["kind"].strip(), category=row["category"].strip(),
                value=parse(row["value"]), valid_from=date.fromisoformat(row["valid_from"]),
                valid_to=date.fromisoformat(row["valid_to"]),
                min_order=money(row["min_order"]) if row["min_order"].strip() else ZERO,
            )
            for row in csv.DictReader(file)
        ])
