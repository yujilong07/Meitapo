"""Orders and their life: draft -> placed -> paid -> shipped -> delivered, with
cancelling before shipping and returns after delivery.

Orders are kept in `data/orders.json` (a list of objects: id, customer, day, currency,
lines [[sku, quantity], ...], code, state). An order is invoiced once it is paid; a
cancelled order is never invoiced, a returned one gets a credit note (invoices.py).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

DATA = Path(__file__).parent / "data" / "orders.json"

STATES = ("draft", "placed", "paid", "shipped", "delivered", "cancelled", "returned")
NEXT = {
    "draft": ("placed", "cancelled"),
    "placed": ("paid", "cancelled"),
    "paid": ("shipped", "cancelled"),
    "shipped": ("delivered",),
    "delivered": ("returned",),
    "cancelled": (),
    "returned": (),
}
INVOICED = ("paid", "shipped", "delivered", "returned")
MAX_LINES = 50
MAX_QUANTITY = 500


class OrderError(ValueError):
    """An order that breaks a rule: a bad line, or a step its state does not allow."""


@dataclass
class Line:
    sku: str
    quantity: int

    def __post_init__(self) -> None:
        if not 0 < self.quantity <= MAX_QUANTITY:
            raise OrderError(f"{self.sku}: a quantity is from 1 to {MAX_QUANTITY}, not {self.quantity}")


@dataclass
class Order:
    id: str
    customer: str
    day: date
    currency: str = "EUR"
    lines: list[Line] = field(default_factory=list)
    code: str = ""  # a promotion code, if the customer gave one
    state: str = "draft"
    history: list[tuple[str, date]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise OrderError(f"{self.id}: unknown state {self.state!r}")
        if len(self.lines) > MAX_LINES:
            raise OrderError(f"{self.id}: at most {MAX_LINES} lines")
        skus = [line.sku for line in self.lines]
        if len(set(skus)) != len(skus):
            raise OrderError(f"{self.id}: a product is on two lines; add up its quantity instead")

    @property
    def invoiced(self) -> bool:
        return self.state in INVOICED

    def add(self, sku: str, quantity: int) -> None:
        """Add units of a product, to its line if it has one. Only a draft changes."""
        if self.state != "draft":
            raise OrderError(f"{self.id} is {self.state}: only a draft changes")
        for line in self.lines:
            if line.sku == sku:
                line.quantity += quantity
                if line.quantity > MAX_QUANTITY:
                    raise OrderError(f"{sku}: at most {MAX_QUANTITY} units")
                return
        if len(self.lines) >= MAX_LINES:
            raise OrderError(f"{self.id}: at most {MAX_LINES} lines")
        self.lines.append(Line(sku, quantity))

    def remove(self, sku: str) -> None:
        if self.state != "draft":
            raise OrderError(f"{self.id} is {self.state}: only a draft changes")
        self.lines = [line for line in self.lines if line.sku != sku]

    def advance(self, state: str, day: date) -> None:
        """Move to `state` on `day`, if the current state allows it."""
        if state not in NEXT[self.state]:
            allowed = ", ".join(NEXT[self.state]) or "nothing"
            raise OrderError(f"{self.id} is {self.state}: it can go on to {allowed}, not {state}")
        if state == "placed" and not self.lines:
            raise OrderError(f"{self.id} has no lines")
        if day < self.day:
            raise OrderError(f"{self.id}: {day} is before the order was made")
        self.history.append((state, day))
        self.state = state


def _order(data: dict) -> Order:
    return Order(
        id=data["id"], customer=data["customer"], day=date.fromisoformat(data["day"]),
        currency=data.get("currency", "EUR"), lines=[Line(sku, int(qty)) for sku, qty in data["lines"]],
        code=data.get("code", ""), state=data.get("state", "draft"),
        history=[(state, date.fromisoformat(day)) for state, day in data.get("history", [])],
    )


def _data(order: Order) -> dict:
    return {
        "id": order.id, "customer": order.customer, "day": order.day.isoformat(), "currency": order.currency,
        "lines": [[line.sku, line.quantity] for line in order.lines], "code": order.code, "state": order.state,
        "history": [[state, day.isoformat()] for state, day in order.history],
    }


def load(path: Path = DATA) -> list[Order]:
    return [_order(item) for item in json.loads(path.read_text(encoding="utf-8"))]


def save(orders: list[Order], path: Path = DATA) -> None:
    text = json.dumps([_data(order) for order in orders], indent=2, ensure_ascii=False)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(text + "\n", encoding="utf-8")
    temporary.replace(path)


def in_month(orders: list[Order], month: str) -> list[Order]:
    """Orders made in `month` ("2026-03")."""
    return [order for order in orders if order.day.isoformat().startswith(month + "-")]
