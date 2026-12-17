import unittest
from decimal import Decimal

from orderdesk import shipping


class ShippingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rates = shipping.load()

    def test_brackets_by_weight(self):
        self.assertEqual(self.rates.quote("IT", 1000, Decimal("10")).price, Decimal("4.90"))
        self.assertEqual(self.rates.quote("IT", 1001, Decimal("10")).price, Decimal("7.90"))
        self.assertEqual(self.rates.quote("US", 3600, Decimal("500")).price, Decimal("34.00"))

    def test_free_over_the_threshold_where_the_zone_has_one(self):
        self.assertTrue(self.rates.quote("DE", 2000, Decimal("99.00")).free)
        self.assertFalse(self.rates.quote("DE", 2000, Decimal("98.99")).free)
        self.assertFalse(self.rates.quote("GB", 2000, Decimal("5000")).free)

    def test_digital_only_is_not_shipped(self):
        self.assertFalse(self.rates.quote("FR", 0, Decimal("10")).shipped)

    def test_limits(self):
        with self.assertRaises(shipping.ShippingError):
            self.rates.quote("IT", 20001, Decimal("10"))
        with self.assertRaises(shipping.ShippingError):
            self.rates.quote("BR", 100, Decimal("10"))


if __name__ == "__main__":
    unittest.main()
