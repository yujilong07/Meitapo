from shop.models import Item


def total(items):
    return sum(item.price for item in items)


def sample():
    return [Item("tea", 30), Item("bread", 25)]
