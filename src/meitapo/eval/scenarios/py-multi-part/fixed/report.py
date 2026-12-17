import sys

from inventory.core import load_items, low_stock, total_value

items = load_items(sys.argv[1])
print(f"Total: {total_value(items):.2f}")
print(f"Low: {', '.join(low_stock(items)) or '-'}")
