import unittest
from decimal import Decimal

from orderdesk import invoices, orders


class InvoicesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.books = invoices.load_books()
        cls.orders = {order.id: order for order in orders.load()}

    def test_a_french_customers_books(self):
        invoice = invoices.build(self.orders["O-2026-0306"], self.books)
        self.assertEqual([line.net for line in invoice.lines], [Decimal("25.46"), Decimal("24.65"), Decimal("5.50"), Decimal("14.50")])
        self.assertEqual([line.vat_rate for line in invoice.lines], [Decimal("5.5"), Decimal("5.5"), Decimal("2.1"), Decimal("20")])
        self.assertEqual((invoice.net, invoice.vat, invoice.gross), (Decimal("70.11"), Decimal("5.78"), Decimal("75.89")))

    def test_an_italian_customer_with_a_code(self):
        invoice = invoices.build(self.orders["O-2026-0302"], self.books)
        self.assertEqual(invoice.gross, Decimal("63.41"))
        self.assertEqual(invoice.lines[-1].sku, "SHIP")

    def test_a_reverse_charged_invoice_says_so(self):
        invoice = invoices.build(self.orders["O-2026-0309"], self.books)
        self.assertEqual(invoice.vat, Decimal("0.00"))
        self.assertIn("Reverse charge", invoice.text())

    def test_a_returned_order_nets_to_nothing(self):
        invoice = invoices.build(self.orders["O-2026-0323"], self.books)
        note = invoices.credit_note(invoice)
        self.assertEqual(invoice.gross + note.gross, Decimal("0.00"))

    def test_only_paid_orders_are_invoiced(self):
        with self.assertRaises(invoices.InvoiceError):
            invoices.build(self.orders["O-2026-0319"], self.books)


if __name__ == "__main__":
    unittest.main()
