from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from decimal import ROUND_DOWN, Decimal

import networkx as nx

from stockmesh.optimization.adapter import adapt_network_analysis
from stockmesh.optimization.geography import haversine_km
from stockmesh.optimization.profitability import evaluate_profitability
from stockmesh.optimization.schemas import (
    CandidateTransfer,
    OptimizationPolicy,
    OptimizationResult,
    Rejection,
    ShortageStore,
    SurplusStore,
)
from stockmesh.preprocessing.units import is_indivisible_unit


def build_business_graph(
    payload: Mapping, policy: OptimizationPolicy, *, today: date | None = None
) -> tuple[nx.DiGraph, OptimizationResult]:
    """Build a directed graph of individually feasible, unallocated transfers."""
    surplus, shortages, rejected_rows = adapt_network_analysis(
        payload, today=today or date.today(), include_demo_data=policy.include_demo_data
    )
    graph = nx.DiGraph(weight_unit="INR per inventory unit")
    for store in [*surplus, *shortages]:
        graph.add_node(store.shop_product_id, store=store)

    recipients_by_product = defaultdict(list)
    for receiver in shortages:
        recipients_by_product[receiver.canonical_product_id].append(receiver)

    candidates, rejected_pairs = [], []
    for supplier in surplus:
        for receiver in recipients_by_product[supplier.canonical_product_id]:
            candidate, reasons = _evaluate_pair(supplier, receiver, policy)
            if candidate is None:
                rejected_pairs.append(
                    Rejection(
                        supplying_shop_product_id=supplier.shop_product_id,
                        receiving_shop_product_id=receiver.shop_product_id,
                        reasons=reasons,
                    )
                )
                continue
            graph.add_edge(
                supplier.shop_product_id,
                receiver.shop_product_id,
                weight=candidate.economics.receiver_landed_cost_inr / candidate.quantity,
                capacity=candidate.quantity,
                distance_km=candidate.distance_km,
                candidate=candidate,
            )
            candidates.append(candidate)

    return graph, OptimizationResult(
        candidates=candidates, rejected_rows=rejected_rows, rejected_pairs=rejected_pairs
    )


def _evaluate_pair(
    supplier: SurplusStore, receiver: ShortageStore, policy: OptimizationPolicy
) -> tuple[CandidateTransfer | None, list[str]]:
    reasons = []
    if supplier.shop_id == receiver.shop_id:
        reasons.append("same_shop")
    if supplier.unit != receiver.unit:
        reasons.append("incompatible_units")
    distance = haversine_km(supplier, receiver)
    if distance > policy.sourcing_radius_km:
        reasons.append("outside_sourcing_radius")
    quote = policy.transfer_quotes.get(supplier.canonical_product_id)
    if quote is None:
        return None, [*reasons, "missing_transfer_price"]
    if quote.unit != supplier.unit:
        reasons.append("transfer_quote_unit_mismatch")
    if reasons:
        return None, reasons

    increment = Decimal("1") if is_indivisible_unit(supplier.unit) else Decimal("0.001")
    quantity = min(
        supplier.transferable_surplus,
        supplier.available_stock,
        supplier.current_stock - supplier.reserved_stock,
        receiver.shortage,
    ).quantize(increment, rounding=ROUND_DOWN)
    if not quantity:
        return None, ["quantity_below_unit_increment"]
    economics = evaluate_profitability(
        supplier, receiver, quantity, distance, quote.price_per_unit_inr, policy
    )
    if economics is None:
        return None, ["value_below_currency_increment"]
    if economics.supplier_margin < policy.minimum_supplier_margin:
        reasons.append("supplier_margin_below_minimum")
    if economics.receiver_margin < policy.minimum_receiver_margin:
        reasons.append("receiver_margin_below_minimum")
    if reasons:
        return None, reasons
    return CandidateTransfer(
        supplier=supplier,
        receiver=receiver,
        quantity=quantity,
        distance_km=distance,
        economics=economics,
        demo_only=supplier.data_provenance != "merchant" or receiver.data_provenance != "merchant",
    ), []
