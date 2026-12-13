"""Reports over a month's invoices: sales per day and per currency, VAT per country and
rate (what the one-stop-shop return declares), and the products that sold most.

Only invoiced orders count (orders.INVOICED); a returned order counts with its invoice
and its credit note, so it adds up to nothing.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from orderdesk import invoices as invoices_module
from orderdesk.invoices import Books, Invoice
from orderdesk.money import ZERO
from orderdesk.orders import Order, in_month


@dataclass(frozen=True)
class VatRow:
    country: str  # "" for lines with no VAT country (exports)
    rate: Decimal
    net: Decimal
    vat: Decimal


def month_invoices(orders: list[Order], books: Books, month: str) -> list[Invoice]:
    """The month's invoices and credit notes, in order of the orders' days."""
    found = []
    for order in sorted(in_month(orders, month), key=lambda o: (o.day, o.id)):
        if not order.invoiced:
            continue
        invoice = invoices_module.build(order, books)
        found.append(invoice)
        if order.state == "returned":
            found.append(invoices_module.credit_note(invoice))
    return found


def sales_by_day(invoices: list[Invoice]) -> dict[date, Decimal]:
    """Gross euros per day."""
    days: dict[date, Decimal] = defaultdict(lambda: ZERO)
    for invoice in invoices:
        days[invoice.order.day] += invoice.gross
    return dict(sorted(days.items()))


def sales_by_currency(invoices: list[Invoice]) -> dict[str, Decimal]:
    """What customers paid, in each currency they paid in."""
    paid: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for invoice in invoices:
        paid[invoice.currency] += invoice.gross_in_currency
    return dict(sorted(paid.items()))


def vat_report(invoices: list[Invoice]) -> list[VatRow]:
    """Net and VAT in euros per (country, rate), from the invoices' own line amounts.
    Reverse-charge and export lines are kept, at a zero rate, under their country
    ("" for exports): they are declared too."""
    sums: dict[tuple[str, Decimal], list[Decimal]] = defaultdict(lambda: [ZERO, ZERO])
    for invoice in invoices:
        country = invoice.treatment.country
        for line in invoice.lines:
            row = sums[(country, line.vat_rate)]
            row[0] += line.net
            row[1] += line.vat
    return [VatRow(country, rate, net, vat) for (country, rate), (net, vat) in sorted(sums.items())]


def vat_total(rows: list[VatRow]) -> Decimal:
    return sum((row.vat for row in rows), ZERO)


def top_products(invoices: list[Invoice], count: int = 5) -> list[tuple[str, int]]:
    """The products sold in the most units (returns subtracted), most first; shipping
    is not a product."""
    units: dict[str, int] = defaultdict(int)
    for invoice in invoices:
        for line in invoice.lines:
            if line.sku != "SHIP":
                units[line.sku] += line.quantity
    ranked = sorted(units.items(), key=lambda item: (-item[1], item[0]))
    return [item for item in ranked if item[1] > 0][:count]


def text(invoices: list[Invoice], month: str) -> str:
    rows = [f"Report for {month}: {len(invoices)} invoices and credit notes"]
    rows.append("Sales by day (EUR, VAT included):")
    rows += [f"  {day}  {amount:>10}" for day, amount in sales_by_day(invoices).items()]
    rows.append("Paid by currency:")
    rows += [f"  {code}  {amount:>10}" for code, amount in sales_by_currency(invoices).items()]
    rows.append("VAT by country and rate (EUR):")
    vat = vat_report(invoices)
    rows += [f"  {row.country or '--'}  {row.rate:>5}%  net {row.net:>10}  VAT {row.vat:>9}" for row in vat]
    rows.append(f"  VAT total {vat_total(vat)}")
    rows.append("Top products: " + ", ".join(f"{sku} ({units})" for sku, units in top_products(invoices)))
    return "\n".join(rows)
