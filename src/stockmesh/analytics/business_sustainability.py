from stockmesh.analytics.business_common import metric
from stockmesh.analytics.business_schemas import Section


def sustainability_report(inventory, transactions, logistics, filters, shop, full_plan):
    metrics = [item for section in (inventory, transactions) for item in section.metrics
               if item.key in {"waste", "waste_events", "redistributed"}]
    planned = next((item for item in logistics.metrics if item.key == "estimated_distance"), None)
    difference = None
    if filters.independent_distance_m is not None and shop is None and full_plan and planned and planned.value is not None:
        difference = filters.independent_distance_m - planned.value
    source = ("execution_versions", filters.distance_baseline_source) if difference is not None else ("execution_versions",)
    metrics.extend([
        metric("distance_reduction", "Estimated reduction in route distance", difference, "m", "estimated", source,
               "Supplied equal-service independent distance minus the entire saved consolidated distance.",
               observed=int(difference is not None), reason=None if difference is not None else
               "Provide a sourced, equal-service distance for one complete, unfiltered proposal group"),
        metric("co2e_reduction", "Estimated transport emissions difference",
               difference * filters.co2e_grams_per_km / 1000 if difference is not None and filters.co2e_grams_per_km else None,
               "g CO2e", "estimated", (*source, filters.factor_source) if filters.factor_source else source,
               "Estimated distance difference in km × supplied g CO2e/km; assumes comparable vehicles and loads. No uncertainty interval is available.",
               observed=int(difference is not None and filters.co2e_grams_per_km is not None),
               reason=None if difference is not None and filters.co2e_grams_per_km else "Requires a comparable distance and sourced emissions factor"),
        metric("avoided_wastage", "Estimated avoided wastage", None, "quantity", "estimated", "inventory_movements",
               "Requires a credible no-redistribution wastage counterfactual."),
        metric("expiry_redistributed", "Expiry-sensitive stock redistributed", None, "quantity", "recorded", "execution_events",
               "Requires verified lot expiry matched to accepted units."),
        metric("avoided_procurement", "Estimated avoided procurement", None, "quantity", "estimated", "execution_versions",
               "Requires a verified otherwise-equivalent purchase counterfactual."),
    ])
    return Section(name="sustainability", metrics=metrics)
