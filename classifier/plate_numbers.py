"""Random, valid and unique plate numbers for each class."""

# Inclusive range of each number part, left to right on the plate.
RANGES = {
    1: ((100, 300), (1000, 9999)),   # rental: series, registration (your spec)
    2: ((100, 300), (1000, 9999)),   # normal: series, registration (your spec)
    3: ((100000, 999999),),          # RS: 6 digits, no leading zero
    4: ((10000, 99999),),            # National Guard: 5 digits
    5: ((10000, 99999),),            # police: 5 digits
    6: ((1, 23), (100000, 999999)),  # official: ministry code 01-23 (Wikipedia
                                     # FR/AR list), then 6 digits
}
FORMATS = {1: "{} {}", 2: "{} {}", 3: "{}", 4: "{}", 5: "{}", 6: "{:02d}-{}"}


def space_size(cls):
    total = 1
    for lo, hi in RANGES[cls]:
        total *= hi - lo + 1
    return total


def unique_numbers(cls, count, rng):
    """`count` different numbers for one class, uniformly random, in random order."""
    total = space_size(cls)
    if count > total:
        raise ValueError(f"class {cls} has only {total} possible numbers")
    numbers = []
    for pick in rng.sample(range(total), count):
        parts = []
        for lo, hi in reversed(RANGES[cls]):
            pick, rest = divmod(pick, hi - lo + 1)
            parts.append(lo + rest)
        numbers.append(FORMATS[cls].format(*reversed(parts)))
    return numbers
