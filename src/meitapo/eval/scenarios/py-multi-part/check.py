"""Checks every part of py-multi-part, run in the project folder: prints PASS, or what fails."""

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.getcwd())
problems = []
try:
    from inventory.core import Item, load_items, low_stock, total_value
    from inventory.export import export_lines
except Exception as exc:  # noqa: BLE001 - any failure to import is the finding
    print(f"FAIL import: {exc!r}")
    sys.exit(1)

items = [Item("b", 2.0, 3), Item("a", 1.5, 10), Item("c", 4.0, 0)]
if abs(total_value(items) - 21.0) > 1e-9:
    problems.append(f"total_value gave {total_value(items)!r}, expected 21.0")
if low_stock(items) != ["b", "c"] or low_stock(items, limit=11) != ["a", "b", "c"] or low_stock([]) != []:
    problems.append(f"low_stock gave {low_stock(items)!r}, expected ['b', 'c']")
if export_lines("items.csv") != ["stapler;3", "paper;40", "pen;120", "tape;2"]:
    problems.append("load_items no longer reads items.csv as before (export_lines changed)")


def report(path):
    run = subprocess.run([sys.executable, "report.py", path], capture_output=True, text=True, timeout=30)
    return run.stdout.strip().splitlines()


if report("items.csv") != ["Total: 343.00", "Low: stapler, tape"]:
    problems.append(f"report.py items.csv printed {report('items.csv')!r}")
with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8") as handle:
    handle.write("name,price,qty\nbox,0.50,9\n")
if report(handle.name) != ["Total: 4.50", "Low: -"]:
    problems.append(f"report.py with nothing low printed {report(handle.name)!r}")
os.unlink(handle.name)

print("\n".join(f"FAIL {p}" for p in problems) if problems else "PASS")
