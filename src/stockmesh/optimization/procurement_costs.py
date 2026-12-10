from collections.abc import Mapping

from stockmesh.optimization.procurement_matching import extended, ticks
from stockmesh.optimization.procurement_schemas import DiscountTier, SupplierQuote


def merchandise_cost(quote: SupplierQuote, quantity: int) -> tuple[int, list[DiscountTier]]:
    applied = [tier for tier in quote.tiers if ticks(tier.threshold) <= quantity]
    if quote.discount_mode == "all_unit":
        return extended(applied[-1].unit_price_paise if applied else quote.unit_price_paise, quantity), applied[-1:]
    numerator = quote.unit_price_paise * quantity
    previous = quote.unit_price_paise
    for tier in applied:
        numerator += (tier.unit_price_paise - previous) * (quantity - ticks(tier.threshold))
        previous = tier.unit_price_paise
    return extended(numerator, 1), [tier for tier in applied if ticks(tier.threshold) < quantity]


def apportion(total: int, weights: Mapping[int, int]) -> dict[int, int]:
    """Cumulative-floor apportionment in ascending key order, exactly reconciled."""
    denominator = sum(weights.values())
    if denominator == 0:
        if total:
            raise ValueError("positive charge without allocation weights")
        return dict.fromkeys(weights, 0)
    result, prefix, prior = {}, 0, 0
    for key, weight in sorted(weights.items()):
        prefix += weight
        cumulative = total * prefix // denominator
        result[key] = cumulative - prior
        prior = cumulative
    return result
