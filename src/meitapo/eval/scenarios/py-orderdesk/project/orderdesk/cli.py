"""Command line: `python3 -m orderdesk.cli invoice O-2026-0301` prints an invoice,
`python3 -m orderdesk.cli report 2026-03` a month's report, `python3 -m orderdesk.cli
advance O-2026-0301 shipped 2026-03-05` moves an order on and saves it."""

from __future__ import annotations

import argparse
import sys
from datetime import date

from orderdesk import invoices, orders, reports


def _find(all_orders: list[orders.Order], order_id: str) -> orders.Order:
    for order in all_orders:
        if order.id == order_id:
            return order
    raise SystemExit(f"no order {order_id}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orderdesk")
    commands = parser.add_subparsers(dest="command", required=True)
    invoice = commands.add_parser("invoice", help="print an order's invoice")
    invoice.add_argument("order")
    report = commands.add_parser("report", help="print a month's report")
    report.add_argument("month", help="YYYY-MM")
    advance = commands.add_parser("advance", help="move an order to its next state")
    advance.add_argument("order")
    advance.add_argument("state", choices=orders.STATES)
    advance.add_argument("day", type=date.fromisoformat)
    args = parser.parse_args(argv)

    all_orders = orders.load()
    if args.command == "advance":
        order = _find(all_orders, args.order)
        try:
            order.advance(args.state, args.day)
        except orders.OrderError as exc:
            print(exc, file=sys.stderr)
            return 1
        orders.save(all_orders)
        print(f"{order.id} is {order.state}")
        return 0
    books = invoices.load_books()
    if args.command == "invoice":
        print(invoices.build(_find(all_orders, args.order), books).text())
    else:
        print(reports.text(reports.month_invoices(all_orders, books, args.month), args.month))
    return 0


if __name__ == "__main__":
    sys.exit(main())
