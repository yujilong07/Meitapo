import unittest
from datetime import date

from orderdesk.orders import Line, Order, OrderError, in_month, load


class OrdersTest(unittest.TestCase):
    def test_life_of_an_order(self):
        order = Order("O-1", "C001", date(2026, 3, 1))
        order.add("BK-001", 1)
        order.add("BK-001", 2)
        self.assertEqual(order.lines, [Line("BK-001", 3)])
        for state in ("placed", "paid", "shipped", "delivered"):
            order.advance(state, date(2026, 3, 2))
        self.assertTrue(order.invoiced)
        with self.assertRaises(OrderError):
            order.advance("cancelled", date(2026, 3, 3))

    def test_only_a_draft_changes(self):
        order = Order("O-2", "C001", date(2026, 3, 1), lines=[Line("BK-001", 1)])
        order.advance("placed", date(2026, 3, 1))
        with self.assertRaises(OrderError):
            order.add("BK-002", 1)

    def test_rules(self):
        with self.assertRaises(OrderError):
            Line("BK-001", 0)
        with self.assertRaises(OrderError):
            Order("O-3", "C001", date(2026, 3, 1), lines=[Line("A", 1), Line("A", 2)])
        with self.assertRaises(OrderError):
            Order("O-4", "C001", date(2026, 3, 1)).advance("placed", date(2026, 3, 1))

    def test_the_shops_orders(self):
        orders = load()
        self.assertEqual(len(in_month(orders, "2026-03")), 14)
        self.assertEqual(sum(o.invoiced for o in orders), 15)


if __name__ == "__main__":
    unittest.main()
