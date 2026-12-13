"""The product catalog: what the shop sells, at which list price, how heavy it is and
which VAT class it falls in.

`data/products.csv` columns: sku, name, category, price (EUR, VAT excluded), weight_g,
vat_class (standard, reduced, super_reduced, zero), active (yes/no).
"""

from __future__ import annotations

import csv
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from orderdesk.money import money

DATA = Path(__file__).parent / "data" / "products.csv"
VAT_CLASSES = ("standard", "reduced", "super_reduced", "zero")


class CatalogError(LookupError):
    """An unknown or inactive product, or a bad catalog line."""


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    category: str
    price: Decimal  # list price in euros, VAT excluded
    weight_g: int
    vat_class: str
    active: bool = True

    def __post_init__(self) -> None:
        if self.vat_class not in VAT_CLASSES:
            raise CatalogError(f"{self.sku}: unknown VAT class {self.vat_class!r}")
        if self.price < 0:
            raise CatalogError(f"{self.sku}: negative price")
        if self.weight_g < 0:
            raise CatalogError(f"{self.sku}: negative weight")


class Catalog:
    def __init__(self, products: list[Product]) -> None:
        self._by_sku: dict[str, Product] = {}
        for product in products:
            if product.sku in self._by_sku:
                raise CatalogError(f"{product.sku} is listed twice")
            self._by_sku[product.sku] = product

    def __iter__(self) -> Iterator[Product]:
        return iter(self._by_sku.values())

    def __len__(self) -> int:
        return len(self._by_sku)

    def __contains__(self, sku: object) -> bool:
        return sku in self._by_sku

    def get(self, sku: str) -> Product:
        """A product that can be ordered."""
        product = self._by_sku.get(sku)
        if product is None:
            raise CatalogError(f"unknown product {sku}")
        if not product.active:
            raise CatalogError(f"{sku} is no longer sold")
        return product

    def any(self, sku: str) -> Product:
        """A product, sold or not (old orders still name it)."""
        product = self._by_sku.get(sku)
        if product is None:
            raise CatalogError(f"unknown product {sku}")
        return product

    def categories(self) -> list[str]:
        return sorted({p.category for p in self})

    def in_category(self, category: str) -> list[Product]:
        return sorted((p for p in self if p.category == category and p.active), key=lambda p: p.sku)

    def search(self, words: str) -> list[Product]:
        """Active products whose name or category holds every word (any case)."""
        wanted = words.lower().split()
        found = [
            p for p in self
            if p.active and all(w in f"{p.name} {p.category}".lower() for w in wanted)
        ]
        return sorted(found, key=lambda p: (p.category, p.name))


def _row(row: dict[str, str]) -> Product:
    try:
        return Product(
            sku=row["sku"].strip(),
            name=row["name"].strip(),
            category=row["category"].strip(),
            price=money(row["price"]),
            weight_g=int(row["weight_g"]),
            vat_class=row["vat_class"].strip(),
            active=row.get("active", "yes").strip().lower() != "no",
        )
    except (KeyError, ValueError) as exc:
        raise CatalogError(f"bad catalog line {row}: {exc}") from None


def load(path: Path = DATA) -> Catalog:
    with path.open(newline="", encoding="utf-8") as file:
        return Catalog([_row(row) for row in csv.DictReader(file)])
