from collections import defaultdict
from decimal import Decimal

from stockmesh.optimization.logistics_schemas import LogisticsIssue, RevisedEconomics
from stockmesh.optimization.procurement_matching import extended, ticks


def reprice(routes, source, procurement, demands, request):
    """Replace freight in upstream proposed terms and check recipient-level budgets."""
    charges = {charge.shipment_id: charge for route in routes for charge in route.charges}
    previous = {shop.shop_id: shop for shop in procurement.shops}
    budgets = {budget.shop_id: budget for budget in request.procurement.budgets}
    allocation = request.procurement.allocation
    economics, rejected, warnings = [], {}, []
    by_shop, purchases = defaultdict(list), defaultdict(list)
    cash = defaultdict(Decimal)

    for key, charge in charges.items():
        item = source.shipments[key]
        shop = item.recipient_shop_id
        by_shop[shop].append(key)
        if item.source == "procurement":
            purchases[shop].append(key)
            continue

        transfer = source.transfers[key]
        terms = transfer.economics
        freight = charge.total_paise
        landed = terms.transfer_subtotal_inr * 100 + terms.platform_fee_inr * 100 + freight
        profit = terms.expected_retail_revenue_inr * 100 - landed
        seller_profit = terms.expected_supplier_profit_inr * 100
        margin = profit / (terms.expected_retail_revenue_inr * 100)
        cash[shop] += landed
        if (
            margin < allocation.policy.minimum_receiver_margin
            or profit < allocation.minimum_receiver_profit_inr_by_shop.get(shop, 0) * 100
            or terms.supplier_margin < allocation.policy.minimum_supplier_margin
            or seller_profit < allocation.minimum_supplier_profit_inr_by_shop.get(item.supplier_shop_id, 0) * 100
        ):
            rejected[key] = "transfer_profit_requirements_not_met_with_routed_freight"
        economics.append(RevisedEconomics(
            shipment_id=key, shop_id=shop, source="transfer", logistics_paise=freight,
            platform_fee_paise=terms.platform_fee_inr * 100, landed_paise=landed,
            expected_profit_paise=profit, expected_margin=margin,
            expected_seller_profit_paise=seller_profit, expected_seller_margin=terms.supplier_margin,
            expected_combined_benefit_paise=profit + seller_profit,
        ))

    for shop, keys in purchases.items():
        cost = sum(source.purchases[key].product_paise for key in keys)
        fees = sum(source.purchases[key].platform_paise for key in keys)
        freight = sum(charges[key].total_paise for key in keys)
        bought = defaultdict(int)
        for key in keys:
            shipment = source.shipments[key]
            bought[shipment.recipient_shop_product_id] += ticks(shipment.quantity)
        revenue = risk = 0
        for product_key, quantity in bought.items():
            demand = demands[product_key]
            served = min(quantity, demand.ticks_needed)
            revenue += served * demand.expected_unit_revenue // 1000
            if demand.rule.overstock:
                risk += extended(demand.rule.overstock.holding_risk_paise_per_unit, quantity - served)
        landed = cost + fees + freight
        cash[shop] += landed
        profit = revenue - landed - risk
        margin = Decimal(profit) / revenue if revenue else Decimal(0)
        budget = budgets[shop]
        if profit < budget.minimum_expected_profit_paise or margin * 10000 < budget.minimum_margin_bps:
            rejected.update(dict.fromkeys(keys, "procurement_profit_requirements_not_met_with_routed_freight"))
        full_basket = all(
            key in charges for key in source.purchases if key in source.shipments
            and source.shipments[key].recipient_shop_id == shop
        )
        # A missing cargo profile can remove a line before it becomes a
        # Shipment. Checking the original purchase balances catches that case.
        full_basket = full_basket and all(
            bought[row.snapshot.shop_product_id] == ticks(row.procurement_quantity)
            for row in procurement.shortages if row.snapshot.shop_id == shop
        )
        individual = previous[shop].individual_landed_paise if full_basket else None
        savings = individual - landed if individual is not None else None
        if savings is not None and savings < 0 and not request.procurement.allow_worse_off:
            rejected.update(dict.fromkeys(keys, "procurement_no_longer_meets_individual_cost_protection"))
        economics.append(RevisedEconomics(
            shop_id=shop, source="procurement", logistics_paise=freight,
            platform_fee_paise=fees, landed_paise=landed, expected_profit_paise=profit,
            expected_margin=margin, procurement_savings_paise=savings,
        ))

    for shop, keys in sorted(by_shop.items()):
        if shop in budgets and cash[shop] > budgets[shop].budget_paise:
            rejected.update(dict.fromkeys(keys, "shop_budget_exceeded_with_routed_freight"))
        independent = [charges[key].independent_paise for key in keys]
        if any(value is None for value in independent):
            warnings.append(LogisticsIssue(reason=f"independent_delivery_cost_unknown:shop:{shop}"))
        elif sum(charges[key].total_paise for key in keys) > sum(independent):
            reason = f"consolidated_delivery_cost_exceeds_independent:shop:{shop}"
            if request.participation_policy == "reject_worse_off":
                rejected.update(dict.fromkeys(keys, reason))
            else:
                warnings.append(LogisticsIssue(reason=reason))
    return economics, rejected, warnings
