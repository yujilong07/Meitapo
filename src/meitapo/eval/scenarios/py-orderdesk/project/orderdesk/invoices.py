"""Invoices: an order's lines priced, discounted, taxed and totalled.

All amounts are computed in euros (the shop's books). An invoice in another currency
shows its total converted at the rate of the order's day as well (currency.py); the
books and the VAT report keep the euro amounts.

Shipping is a line of its own: its price from shipping.py, taxed at the standard rate
under the same treatment as the goods (tax.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from orderdesk import catalog as catalog_module
from orderdesk import currency, pricing, shipping, tax
from orderdesk.customers import Customers
from orderdesk.money import ZERO, format_amount, total
from orderdesk.orders import Order


class InvoiceError(ValueError):
    """An order that cannot be invoiced."""


@dataclass(frozen=True)
class InvoiceLine:
    sku: str
    description: str
    quantity: int
    unit_price: Decimal
    amount: Decimal
    discount: Decimal
    net: Decimal
    vat_rate: Decimal
    vat: Decimal

    @property
    def gross(self) -> Decimal:
        return self.net + self.vat


@dataclass(frozen=True)
class Invoice:
    number: str
    order: Order
    customer_country: str
    treatment: tax.Treatment
    lines: list[InvoiceLine] = field(default_factory=list)
    rate: Decimal = Decimal(1)  # units of the order's currency per euro, on the order's day

    @property
    def net(self) -> Decimal:
        return total(line.net for line in self.lines)

    @property
    def vat(self) -> Decimal:
        return total(line.vat for line in self.lines)

    @property
    def gross(self) -> Decimal:
        return self.net + self.vat

    @property
    def currency(self) -> str:
        return self.order.currency

    @property
    def gross_in_currency(self) -> Decimal:
        """The total in the order's currency (the euro total at the order day's rate)."""
        return total([self.gross * self.rate])

    def text(self) -> str:
        rows = [f"Invoice {self.number} for order {self.order.id} of {self.order.day}"]
        for line in self.lines:
            rows.append(
                f"  {line.sku:<8} {line.description[:32]:<32} {line.quantity:>4} x {line.unit_price:>8}"
                f"  -{line.discount:>7}  {line.net:>9}  VAT {line.vat_rate:>4}% {line.vat:>8}"
            )
        rows.append(f"  net {format_amount(self.net, 'EUR')}, VAT {format_amount(self.vat, 'EUR')},"
                    f" total {format_amount(self.gross, 'EUR')}")
        if self.currency != currency.BASE:
            rows.append(f"  total {format_amount(self.gross_in_currency, self.currency)} at {self.rate} per euro")
        if note := self.treatment.note():
            rows.append(f"  {note}")
        return "\n".join(rows)


@dataclass
class Books:
    """Everything an invoice is built from."""

    catalog: catalog_module.Catalog
    customers: Customers
    promotions: pricing.Promotions
    vat: tax.VatTable
    shipping: shipping.Rates
    rates: currency.RateTable


def build(order: Order, books: Books) -> Invoice:
    if not order.invoiced:
        raise InvoiceError(f"{order.id} is {order.state}: only a paid order is invoiced")
    if not order.lines:
        raise InvoiceError(f"{order.id} has no lines")
    customer = books.customers.get(order.customer)
    items = [(books.catalog.any(line.sku), line.quantity) for line in order.lines]
    priced = pricing.price_lines(items, customer)
    promotion = books.promotions.get(order.code) if order.code else None
    priced = pricing.apply_code(priced, promotion, order.day)

    treatment = books.vat.treatment(customer)
    lines = []
    for line in priced:
        rate = books.vat.line_rate(treatment, line.product.vat_class)
        lines.append(InvoiceLine(
            sku=line.product.sku, description=line.product.name, quantity=line.quantity,
            unit_price=line.unit_price, amount=line.amount, discount=line.discount, net=line.net,
            vat_rate=rate, vat=tax.line_vat(line.net, rate),
        ))

    weight = sum(line.product.weight_g * line.quantity for line in priced)
    goods = sum((line.net for line in priced), ZERO)
    quote = books.shipping.quote(customer.country, weight, goods)
    if quote.shipped:
        rate = books.vat.line_rate(treatment, tax.SHIPPING_CLASS)
        description = f"Shipping, {quote.zone} zone, {weight} g" + (" (free)" if quote.free else "")
        lines.append(InvoiceLine(
            sku="SHIP", description=description, quantity=1, unit_price=quote.price, amount=quote.price,
            discount=ZERO, net=quote.price, vat_rate=rate, vat=tax.line_vat(quote.price, rate),
        ))
    return Invoice(
        number=f"INV-{order.id}", order=order, customer_country=customer.country, treatment=treatment,
        lines=lines, rate=books.rates.rate_on(order.currency, order.day),
    )


def credit_note(invoice: Invoice) -> Invoice:
    """The invoice reversed, for a returned order: every amount negated."""
    if invoice.order.state != "returned":
        raise InvoiceError(f"{invoice.order.id} was not returned")
    lines = [
        InvoiceLine(
            sku=line.sku, description=line.description, quantity=-line.quantity, unit_price=line.unit_price,
            amount=-line.amount, discount=-line.discount, net=-line.net, vat_rate=line.vat_rate, vat=-line.vat,
        )
        for line in invoice.lines
    ]
    return Invoice(
        number=f"CN-{invoice.order.id}", order=invoice.order, customer_country=invoice.customer_country,
        treatment=invoice.treatment, lines=lines, rate=invoice.rate,
    )


def load_books() -> Books:
    from orderdesk import customers as customers_module

    return Books(
        catalog=catalog_module.load(), customers=customers_module.load(), promotions=pricing.load(),
        vat=tax.load(), shipping=shipping.load(), rates=currency.load(),
    )
