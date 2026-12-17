import unittest
from datetime import date
from decimal import Decimal

from orderdesk import currency


class RatesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rates = currency.load()

    def test_euro_is_one(self):
        self.assertEqual(self.rates.rate_on("EUR", date(2026, 3, 5)), Decimal(1))

    def test_a_rate_holds_until_the_next_change(self):
        self.assertEqual(self.rates.rate_on("USD", date(2026, 1, 20)), Decimal("1.0850"))
        self.assertEqual(self.rates.rate_on("USD", date(2026, 3, 15)), Decimal("1.1040"))
        self.assertEqual(self.rates.rate_on("PLN", date(2026, 2, 28)), Decimal("4.3120"))
        self.assertEqual(self.rates.rate_on("UAH", date(2026, 12, 31)), Decimal("46.050"))

    def test_no_rate_before_the_first(self):
        with self.assertRaises(currency.RateError):
            self.rates.rate_on("USD", date(2025, 12, 31))
        with self.assertRaises(currency.RateError):
            self.rates.rate_on("JPY", date(2026, 3, 1))

    def test_conversions_round_to_cents(self):
        self.assertEqual(self.rates.from_euros(Decimal("100.00"), "GBP", date(2026, 2, 10)), Decimal("85.10"))
        self.assertEqual(self.rates.to_euros(Decimal("100.00"), "USD", date(2026, 1, 10)), Decimal("92.17"))

    def test_a_correction_replaces_the_days_rate(self):
        table = currency.RateTable()
        table.add(date(2026, 1, 1), "CHF", Decimal("0.95"))
        table.add(date(2026, 1, 1), "CHF", Decimal("0.94"))
        self.assertEqual(table.changes("CHF"), [(date(2026, 1, 1), Decimal("0.94"))])


if __name__ == "__main__":
    unittest.main()
