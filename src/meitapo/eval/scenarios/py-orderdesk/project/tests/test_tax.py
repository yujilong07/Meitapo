import unittest
from decimal import Decimal

from orderdesk import customers, tax


class TaxTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.vat = tax.load()
        cls.customers = customers.load()

    def test_private_customers_pay_their_countrys_rate(self):
        treatment = self.vat.treatment(self.customers.get("C005"))  # France
        self.assertTrue(treatment.taxed)
        self.assertEqual(self.vat.line_rate(treatment, "reduced"), Decimal("5.5"))
        self.assertEqual(self.vat.line_rate(treatment, "super_reduced"), Decimal("2.1"))

    def test_businesses_elsewhere_in_the_eu_are_reverse_charged(self):
        treatment = self.vat.treatment(self.customers.get("C004"))  # Germany, VAT id
        self.assertTrue(treatment.reverse_charge)
        self.assertEqual(self.vat.line_rate(treatment, "standard"), Decimal(0))
        self.assertIn("Reverse charge", treatment.note())

    def test_outside_the_eu_is_export(self):
        for customer in ("C007", "C008", "C011"):
            treatment = self.vat.treatment(self.customers.get(customer))
            self.assertTrue(treatment.export, customer)
            self.assertEqual(self.vat.line_rate(treatment, "standard"), Decimal(0))

    def test_line_vat_rounds_each_line(self):
        self.assertEqual(tax.line_vat(Decimal("28.80"), Decimal(22)), Decimal("6.34"))
        self.assertEqual(tax.line_vat(Decimal("0.05"), Decimal(10)), Decimal("0.01"))

    def test_unknown_rate(self):
        with self.assertRaises(tax.TaxError):
            self.vat.rate("IT", "luxury")


if __name__ == "__main__":
    unittest.main()
