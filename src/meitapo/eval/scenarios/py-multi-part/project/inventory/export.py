"""Exports the items as lines of text (used by the shop's nightly job)."""

from inventory.core import load_items


def export_lines(path):
    return [f"{item.name};{item.qty}" for item in load_items(path)]
