from collections import defaultdict
from dataclasses import dataclass

from stockmesh.optimization.allocation_problem import TICKS_PER_UNIT
from stockmesh.optimization.procurement_costs import apportion, merchandise_cost
from stockmesh.optimization.procurement_matching import Demand, Offer, extended, ticks, units
from stockmesh.optimization.procurement_schemas import (
    ProductOrder, ProcurementCost, QuotedPurchase, SupplierOrder,
)


@dataclass
class Plan:
    orders: list[SupplierOrder]
    purchased: dict[int, int]
    cost_by_shop: dict[int, ProcurementCost]
    revenue: dict[int, int]
    holding: dict[int, int]

    @property
    def cost(self) -> ProcurementCost:
        return sum(self.cost_by_shop.values(), ProcurementCost())


def validate_plan(offers, demands, budgets, cash, quantities, *, basis, individual, targets=None) -> Plan:
    """Reconstruct every cost and constraint from the solver's integer decisions."""
    valid = {offer.key: offer for offer in offers}
    purchased, supply = defaultdict(int), defaultdict(int)
    groups = defaultdict(lambda: defaultdict(list))
    for key, amount in sorted(quantities.items()):
        if key not in valid or type(amount) is not int or amount <= 0:
            raise ValueError("unknown_procurement_edge_or_invalid_quantity")
        offer = valid[key]
        supplier, quote, snapshot = offer.supplier, offer.quote, offer.demand.balance.snapshot
        if amount % ticks(quote.pack_size):
            raise ValueError("invalid_shipment_pack_multiple")
        purchased[key[1]] += amount
        supply[supplier.supplier_id, quote.quote_id] += amount
        if supply[supplier.supplier_id, quote.quote_id] > ticks(quote.available_quantity):
            raise ValueError("supplier_capacity_exceeded")
        group = (supplier.supplier_id, snapshot.shop_id if individual else None)
        groups[group][quote.quote_id].append((offer, amount))

    if any(amount > demands[key].maximum_ticks for key, amount in purchased.items()):
        raise ValueError("procurement_exceeds_shop_requirement")
    if targets is not None and any(purchased.get(key, 0) != targets.get(key, 0) for key in demands):
        raise ValueError("comparison_basket_mismatch")
    orders, shop_costs = [], defaultdict(ProcurementCost)
    for group in groups.values():
        order = _price_order(group, basis)
        orders.append(order)
        for shop, cost in order.cost_by_shop.items():
            shop_costs[shop] += cost

    revenue, holding = defaultdict(int), defaultdict(int)
    for key, amount in purchased.items():
        demand: Demand = demands[key]
        shop = demand.balance.snapshot.shop_id
        served = min(amount, demand.ticks_needed)
        revenue[shop] += served * demand.expected_unit_revenue // TICKS_PER_UNIT
        if demand.rule.overstock:
            holding[shop] += extended(demand.rule.overstock.holding_risk_paise_per_unit, amount - served)
    for shop, cost in shop_costs.items():
        profit = revenue[shop] - cost.landed - holding[shop]
        if cost.landed > cash[shop]:
            raise ValueError("shop_budget_exceeded")
        if profit < budgets[shop].minimum_expected_profit_paise or (
            profit * 10000 < revenue[shop] * budgets[shop].minimum_margin_bps
        ):
            raise ValueError("shop_profit_requirements_not_met")
    return Plan(orders, dict(purchased), dict(shop_costs), dict(revenue), dict(holding))


def _price_order(group, basis) -> SupplierOrder:
    supplier = next(iter(group.values()))[0][0].supplier
    products, weights = [], defaultdict(int)
    shop_costs = defaultdict(ProcurementCost)
    unit_totals = defaultdict(int)
    merchandise = 0
    for lines in group.values():
        offer: Offer = lines[0][0]
        quote = offer.quote
        quantities = {item.demand.balance.snapshot.shop_id: amount for item, amount in lines}
        total = sum(quantities.values())
        if (
            total % ticks(quote.order_multiple or quote.pack_size)
            or (quote.minimum_quantity is not None and total < ticks(quote.minimum_quantity))
            or (quote.maximum_quantity is not None and total > ticks(quote.maximum_quantity))
        ):
            raise ValueError("invalid_quote_order_quantity")
        cost, tiers = merchandise_cost(quote, total)
        merchandise += cost
        unit_totals[quote.unit] += total
        product_shares = apportion(cost, quantities)
        freight = extended(quote.variable_delivery_paise_per_unit, total)
        freight_shares = apportion(freight, quantities)
        purchases = []
        for item, amount in lines:
            snapshot = item.demand.balance.snapshot
            shop = snapshot.shop_id
            shop_costs[shop] += ProcurementCost(
                product_paise=product_shares[shop], variable_delivery_paise=freight_shares[shop],
            )
            purchases.append(QuotedPurchase(
                shop_product=snapshot, quantity=units(amount),
                product_paise=product_shares[shop], variable_delivery_paise=freight_shares[shop],
            ))
            weights[shop] += {
                "quantity": amount,
                "weight": amount * (quote.weight_grams_per_unit or 0),
                "purchase_value": product_shares[shop],
            }[basis]
        products.append(ProductOrder(
            quote=quote, quantity=units(total), applied_tiers=tiers, expected_arrival=offer.arrival,
            purchases=purchases,
        ))
    if merchandise < supplier.minimum_order_value_paise or (
        supplier.minimum_order_quantity is not None
        and unit_totals[supplier.minimum_order_unit] < ticks(supplier.minimum_order_quantity)
    ):
        raise ValueError("supplier_moq_not_met")
    if basis == "quantity" and len(unit_totals) > 1:
        raise ValueError("quantity_based_allocation_mixes_units")
    delivery = apportion(supplier.fixed_delivery_paise, weights)
    fees = apportion(supplier.platform_fee_paise, weights)
    for shop in weights:
        shop_costs[shop] += ProcurementCost(shared_delivery_paise=delivery[shop], platform_fee_paise=fees[shop])
    cost = sum(shop_costs.values(), ProcurementCost())
    return SupplierOrder(
        supplier_id=supplier.supplier_id, supplier_provenance=supplier.provenance,
        reliability_score=supplier.reliability_score, products=products, cost=cost,
        landed_paise=cost.landed, cost_by_shop=dict(shop_costs),
    )
