"""Money arithmetic: amounts are Decimal, rounded to cents half up (as an accountant
rounds, not half to even).

Every amount the shop shows or books goes through `money`. Intermediate results
(a unit price times a quantity before a discount, a converted amount before tax) may
carry more digits; they are rounded once, where the documents say so.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
HUNDRED = Decimal(100)


class MoneyError(ValueError):
    """An amount that cannot be read or is out of range."""


def parse(value: str | int | float | Decimal) -> Decimal:
    """Read an amount from a file or a form. Floats are read through their shortest
    text form, so 0.1 stays 0.1."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        value = repr(value)
    try:
        amount = Decimal(str(value).strip().replace(",", "."))
    except InvalidOperation:
        raise MoneyError(f"not an amount: {value!r}") from None
    if not amount.is_finite():
        raise MoneyError(f"not a finite amount: {value!r}")
    return amount


def money(value: str | int | float | Decimal) -> Decimal:
    """An amount rounded to cents, half up: 2.345 -> 2.35, -2.345 -> -2.35."""
    return parse(value).quantize(CENT, rounding=ROUND_HALF_UP)


def percent_of(amount: Decimal, rate: Decimal) -> Decimal:
    """`rate` percent of `amount`, not rounded."""
    return amount * rate / HUNDRED


def apply_percent_off(amount: Decimal, rate: Decimal) -> Decimal:
    """The amount less `rate` percent, not rounded."""
    if rate < 0 or rate > HUNDRED:
        raise MoneyError(f"a discount of {rate}% is out of range")
    return amount - percent_of(amount, rate)


def total(amounts: Iterable[Decimal]) -> Decimal:
    """The sum of amounts already in cents (the result is in cents too)."""
    result = ZERO
    for amount in amounts:
        result += amount
    return money(result)


def allocate(amount: Decimal, weights: Sequence[Decimal]) -> list[Decimal]:
    """Split `amount` (in cents) over the weights so that the parts add up to it exactly:
    each part rounded down to a cent, then the cents left over go to the parts with the
    largest remainders (the first of equal ones). Used to spread an order discount over
    its lines.

    >>> allocate(Decimal("10.00"), [Decimal(1), Decimal(1), Decimal(1)])
    [Decimal('3.34'), Decimal('3.33'), Decimal('3.33')]
    """
    if not weights:
        return []
    amount = money(amount)
    whole = sum(weights, Decimal(0))
    if whole <= 0:
        raise MoneyError("weights must add up to more than zero")
    cents = int(amount / CENT)
    sign = -1 if cents < 0 else 1
    cents = abs(cents)
    exact = [Decimal(cents) * w / whole for w in weights]
    parts = [int(e) for e in exact]
    left = cents - sum(parts)
    order = sorted(range(len(weights)), key=lambda i: (-(exact[i] - parts[i]), i))
    for i in order[:left]:
        parts[i] += 1
    return [sign * Decimal(p) * CENT for p in parts]


def split_evenly(amount: Decimal, count: int) -> list[Decimal]:
    """`amount` in `count` parts that differ by at most a cent, larger ones first."""
    if count <= 0:
        raise MoneyError("cannot split into no parts")
    return allocate(amount, [Decimal(1)] * count)


def format_amount(amount: Decimal, currency: str) -> str:
    """`1234.5, "EUR"` -> `"1 234.50 EUR"` (a thin space would be nicer; files stay ASCII)."""
    sign = "-" if amount < 0 else ""
    whole, _, cents = f"{abs(money(amount)):.2f}".partition(".")
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    return f"{sign}{' '.join(groups)}.{cents} {currency}"
