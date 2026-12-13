import unittest
from datetime import date
from decimal import Decimal

from orderdesk import catalog, customers, pricing


class PricingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = catalog.load()
        cls.customers = customers.load()
        cls.promotions = pricing.load()

    def test_wholesale_and_quantity_breaks(self):
        notebook = self.catalog.get("NB-003")  # 11.20
        retail, wholesale = self.customers.get("C001"), self.customers.get("C002")
        self.assertEqual(pricing.unit_price(notebook, retail, 1), Decimal("11.20"))
        self.assertEqual(pricing.unit_price(notebook, retail, 10), Decimal("10.64"))
        self.assertEqual(pricing.unit_price(notebook, wholesale, 9), Decimal("9.52"))
        self.assertEqual(pricing.unit_price(notebook, wholesale, 50), Decimal("8.57"))

    def test_percent_code_on_its_category(self):
        lines = pricing.price_lines([(self.catalog.get("BK-002"), 2), (self.catalog.get("NP-002"), 1)], self.customers.get("C005"))
        coded = pricing.apply_code(lines, self.promotions.get("books15"), date(2026, 3, 15))
        self.assertEqual([line.discount for line in coded], [Decimal("4.35"), Decimal("0.00")])

    def test_codes_hold_on_their_last_day_and_not_after(self):
        lines = pricing.price_lines([(self.catalog.get("BK-002"), 1)], self.customers.get("C001"))
        pricing.apply_code(lines, self.promotions.get("BOOKS15"), date(2026, 3, 15))
        with self.assertRaises(pricing.PromotionError):
            pricing.apply_code(lines, self.promotions.get("BOOKS15"), date(2026, 3, 16))

    def test_minimum_order(self):
        lines = pricing.price_lines([(self.catalog.get("TE-003"), 1)], self.customers.get("C001"))
        with self.assertRaises(pricing.PromotionError):
            pricing.apply_code(lines, self.promotions.get("TEA5"), date(2026, 3, 1))

    def test_fixed_code_is_spread_and_never_more_than_the_goods(self):
        lines = pricing.price_lines([(self.catalog.get("GI-002"), 1), (self.catalog.get("GI-004"), 2)], self.customers.get("C011"))
        coded = pricing.apply_code(lines, self.promotions.get("WELCOME"), date(2026, 3, 20))
        self.assertEqual([line.discount for line in coded], [Decimal("4.62"), Decimal("2.88")])

    def test_bundle_gives_every_third_unit(self):
        lines = pricing.price_lines([(self.catalog.get("PA-001"), 7)], self.customers.get("C001"))
        coded = pricing.apply_code(lines, self.promotions.get("INK3FOR2"), date(2026, 5, 1))
        self.assertEqual(coded[0].discount, Decimal("15.60"))
        self.assertEqual(coded[0].net, Decimal("39.00"))

    def test_unknown_code(self):
        with self.assertRaises(pricing.PromotionError):
            self.promotions.get("NOPE")


if __name__ == "__main__":
    unittest.main()
