import unittest
from decimal import Decimal

from orderdesk import invoices, orders, reports


class MarchReportTest(unittest.TestCase):
    """The March figures the accountant checked by hand against the invoices."""

    @classmethod
    def setUpClass(cls):
        cls.invoices = reports.month_invoices(orders.load(), invoices.load_books(), "2026-03")

    def test_vat_by_country_and_rate(self):
        rows = [(row.country, row.rate, row.net, row.vat) for row in reports.vat_report(self.invoices)]
        expected = [
            ("", "0", "711.19", "0.00"),
            ("AT", "0", "421.35", "0.00"),
            ("DE", "0", "559.52", "0.00"),
            ("DE", "19", "17.48", "3.32"),
            ("FR", "2.1", "5.50", "0.12"),
            ("FR", "5.5", "50.11", "2.76"),
            ("FR", "20", "14.50", "2.90"),
            ("IT", "4", "198.18", "7.93"),
            ("IT", "22", "346.65", "76.27"),
            ("PL", "5", "14.20", "0.71"),
            ("PL", "23", "72.50", "16.68"),
        ]
        self.assertEqual(rows, [(c, Decimal(r), Decimal(n), Decimal(v)) for c, r, n, v in expected])
        self.assertEqual(reports.vat_total(reports.vat_report(self.invoices)), Decimal("110.69"))

    def test_paid_by_currency(self):
        self.assertEqual(reports.sales_by_currency(self.invoices), {
            "EUR": Decimal("1706.59"), "GBP": Decimal("375.75"), "PLN": Decimal("445.30"), "USD": Decimal("298.28"),
        })

    def test_top_products(self):
        self.assertEqual(reports.top_products(self.invoices, 3), [("PN-006", 60), ("TE-002", 32), ("KI-004", 30)])

    def test_a_returned_order_adds_nothing(self):
        days = reports.sales_by_day(self.invoices)
        self.assertEqual(str(days[min(d for d in days if d.day == 23)]), "0.00")


if __name__ == "__main__":
    unittest.main()
