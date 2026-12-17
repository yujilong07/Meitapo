"""The warehouse's items, read from a CSV file with the columns name, price, qty."""

import csv
from dataclasses import dataclass


@dataclass
class Item:
    name: str
    price: float
    qty: int


def load_items(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return [Item(row["name"], float(row["price"]), int(row["qty"])) for row in csv.DictReader(handle)]
