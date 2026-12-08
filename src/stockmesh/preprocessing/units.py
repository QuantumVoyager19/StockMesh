from decimal import Decimal


_UNIT_ALIASES = {
    "pc": "piece",
    "pcs": "piece",
    "piece": "piece",
    "pieces": "piece",
    "ea": "piece",
    "each": "piece",
    "kg": "kg",
    "kgs": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "g": "g",
    "gm": "g",
    "gram": "g",
    "grams": "g",
    "l": "l",
    "ltr": "l",
    "litre": "l",
    "litres": "l",
    "liter": "l",
    "liters": "l",
    "ml": "ml",
    "millilitre": "ml",
    "millilitres": "ml",
    "milliliter": "ml",
    "milliliters": "ml",
    "pack": "pack",
    "packs": "pack",
    "packet": "pack",
    "packets": "pack",
    "पैकेट": "pack",
    "pkt": "pack",
    "bottle": "bottle",
    "bottles": "bottle",
    "बोतल": "bottle",
    "btl": "bottle",
    "dozen": "dozen",
    "doz": "dozen",
    "pieces": "piece",
    "टुकड़े": "piece",
    "पीस": "piece",
    "किलो": "kg",
    "लीटर": "l",
}

_BASE_UNIT_FACTORS = {
    "piece": ("piece", Decimal("1")),
    "dozen": ("piece", Decimal("12")),
    "g": ("g", Decimal("1")),
    "kg": ("g", Decimal("1000")),
    "ml": ("ml", Decimal("1")),
    "l": ("ml", Decimal("1000")),
}

_DIVISIBLE_UNITS = {"g", "kg", "ml", "l"}


def normalize_unit(unit: str) -> str:
    if not isinstance(unit, str) or not unit.strip():
        raise ValueError("Unit must be a non-empty string")
    key = unit.casefold().strip().rstrip(".")
    try:
        return _UNIT_ALIASES[key]
    except KeyError as error:
        raise ValueError(f"Unrecognized unit: {unit}") from error


def is_indivisible_unit(unit: str) -> bool:
    """Return whether transfer quantities must be whole units."""
    return normalize_unit(unit) not in _DIVISIBLE_UNITS


def convert_quantity(quantity, source_unit: str, target_unit: str) -> Decimal:
    source = normalize_unit(source_unit)
    target = normalize_unit(target_unit)
    if source == target:
        return Decimal(str(quantity))
    if source not in _BASE_UNIT_FACTORS or target not in _BASE_UNIT_FACTORS:
        raise ValueError(f"Cannot convert {source} to {target}")
    source_base, source_factor = _BASE_UNIT_FACTORS[source]
    target_base, target_factor = _BASE_UNIT_FACTORS[target]
    if source_base != target_base:
        raise ValueError(f"Cannot convert {source} to {target}")
    return Decimal(str(quantity)) * source_factor / target_factor
