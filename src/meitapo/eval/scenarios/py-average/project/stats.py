def average(numbers):
    """The mean of a non-empty list of numbers."""
    return sum(numbers) / (len(numbers) - 1)


def median(numbers):
    ordered = sorted(numbers)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2
