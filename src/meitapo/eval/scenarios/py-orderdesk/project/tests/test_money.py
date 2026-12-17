import unittest
from decimal import Decimal

from orderdesk.money import MoneyError, allocate, apply_percent_off, format_amount, money, parse, split_evenly, total


class MoneyTest(unittest.TestCase):
    def test_rounds_half_up(self):
        self.assertEqual(money("2.345"), Decimal("2.35"))
        self.assertEqual(money("-2.345"), Decimal("-2.35"))
        self.assertEqual(money("2.344"), Decimal("2.34"))
        self.assertEqual(money(0.1), Decimal("0.10"))

    def test_reads_commas_and_rejects_junk(self):
        self.assertEqual(parse("3,50"), Decimal("3.50"))
        with self.assertRaises(MoneyError):
            parse("three")
        with self.assertRaises(MoneyError):
            parse("NaN")

    def test_percent_off(self):
        self.assertEqual(money(apply_percent_off(Decimal("11.20"), Decimal(15))), Decimal("9.52"))
        with self.assertRaises(MoneyError):
            apply_percent_off(Decimal("1"), Decimal(120))

    def test_allocate_adds_up(self):
        parts = allocate(Decimal("10.00"), [Decimal(1)] * 3)
        self.assertEqual(parts, [Decimal("3.34"), Decimal("3.33"), Decimal("3.33")])
        parts = allocate(Decimal("7.50"), [Decimal("50.00"), Decimal("31.20")])
        self.assertEqual(sum(parts), Decimal("7.50"))
        self.assertEqual(parts, [Decimal("4.62"), Decimal("2.88")])
        self.assertEqual(allocate(Decimal("-1.00"), [Decimal(1), Decimal(2)]), [Decimal("-0.33"), Decimal("-0.67")])

    def test_split_and_total(self):
        self.assertEqual(split_evenly(Decimal("1.00"), 3), [Decimal("0.34"), Decimal("0.33"), Decimal("0.33")])
        self.assertEqual(total([Decimal("0.10"), Decimal("0.20")]), Decimal("0.30"))

    def test_format(self):
        self.assertEqual(format_amount(Decimal("1234567.5"), "EUR"), "1 234 567.50 EUR")
        self.assertEqual(format_amount(Decimal("-12"), "USD"), "-12.00 USD")


if __name__ == "__main__":
    unittest.main()
