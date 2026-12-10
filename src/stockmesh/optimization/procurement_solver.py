from collections import defaultdict
from dataclasses import dataclass
from time import perf_counter

from stockmesh.optimization.allocation_problem import TICKS_PER_UNIT
from stockmesh.optimization.procurement_matching import Demand, Offer, extended, ticks
from stockmesh.optimization.procurement_schemas import ProcurementBudget


LIMIT = 2**60


@dataclass
class Outcome:
    status: str
    primary: str | None = None
    secondary: str | None = None
    quantities: dict[tuple[str, int], int] | None = None
    cost: int | None = None
    message: str | None = None


@dataclass
class SolveSession:
    deadline: float
    seed: int
    solver_time_ms: float = 0

    def run(self, model: "ProcurementModel", *, exact_basket: bool = False) -> Outcome:
        started = perf_counter()
        try:
            if exact_basket:
                return model.solve(self.deadline, self.seed, exact_basket=True)
            return model.solve(self.deadline, self.seed)
        finally:
            self.solver_time_ms += (perf_counter() - started) * 1000


class ProcurementModel:
    def __init__(
        self, offers: list[Offer], demands: dict[int, Demand], budgets: dict[int, ProcurementBudget],
        cash: dict[int, int], *, basis: str, individual: bool,
        targets: dict[int, int] | None = None,
    ):
        from ortools.sat.python import cp_model

        self.model = cp_model.CpModel()
        self.variables = {}
        groups = defaultdict(lambda: defaultdict(list))
        shared_capacity = defaultdict(list)
        quantities_by_product = defaultdict(list)
        for offer in offers:
            supplier, quote, demand = offer.supplier, offer.quote, offer.demand
            shop = demand.balance.snapshot.shop_id
            pack = ticks(quote.pack_size)
            cap = min(demand.maximum_ticks, ticks(quote.available_quantity))
            order = self._var(0, cap // pack, "packs")
            self.variables[offer.key] = (order, pack)
            quantity = self._bounded(order * pack, cap, "quantity")
            groups[supplier.supplier_id, shop if individual else None][quote.quote_id].append(
                (offer, shop, quantity, cap)
            )
            shared_capacity[supplier.supplier_id, quote.quote_id].append((quantity, ticks(quote.available_quantity)))
            quantities_by_product[offer.key[1]].append(quantity)
        for lines in shared_capacity.values():
            self.model.add(sum(quantity for quantity, _ in lines) <= lines[0][1])

        shop_costs = defaultdict(list)
        for group in groups.values():
            self._order(group, basis, shop_costs)

        fulfillment, expense = [], []
        revenues, holdings, participation = defaultdict(list), defaultdict(list), defaultdict(list)
        for key, demand in demands.items():
            shop = demand.balance.snapshot.shop_id
            purchased = self._bounded(sum(quantities_by_product[key]), demand.maximum_ticks, "purchased")
            if targets is not None:
                self.model.add(purchased == targets.get(key, 0))
            served = self._var(0, demand.ticks_needed, "served")
            self.model.add_min_equality(served, [purchased, demand.ticks_needed])
            fulfillment.append(served)
            # Revenue rounds down, cash charges and holding risk round up.
            revenues[shop].append(self._divide(
                served * demand.expected_unit_revenue, TICKS_PER_UNIT,
                extended(demand.expected_unit_revenue, demand.ticks_needed), "revenue",
            ))
            participation[shop].append(purchased)
            if demand.rule.overstock:
                risk = demand.rule.overstock.holding_risk_paise_per_unit
                holdings[shop].append(self._divide(
                    (purchased - served) * risk + TICKS_PER_UNIT - 1, TICKS_PER_UNIT,
                    extended(risk, demand.maximum_ticks), "holding",
                ))

        for shop, purchases in participation.items():
            active = self._active(sum(purchases), "participation")
            landed, holding, revenue = sum(shop_costs[shop]), sum(holdings[shop]), sum(revenues[shop])
            self.model.add(landed <= cash[shop])
            self.model.add(revenue - landed - holding >= budgets[shop].minimum_expected_profit_paise).only_enforce_if(active)
            bps = budgets[shop].minimum_margin_bps
            if bps:
                self.model.add((10000 - bps) * revenue >= 10000 * (landed + holding))
            expense.append(landed + holding)
        self.fulfillment = sum(fulfillment)
        self.expense = sum(expense)

    def _order(self, groups, basis, shop_costs):
        supplier = next(iter(groups.values()))[0][0].supplier
        product_costs, total_quantities = [], []
        weights = defaultdict(list)
        unit_activations = defaultdict(list)
        weight_ceiling = 0
        for lines in groups.values():
            quote = lines[0][0].quote
            cap = min(
                sum(capacity for _, _, _, capacity in lines),
                ticks(min(quote.available_quantity, quote.maximum_quantity or quote.available_quantity)),
            )
            quantities = {shop: quantity for _, shop, quantity, _ in lines}
            total = self._bounded(sum(quantities.values()), cap, "quote_total")
            active = self._active(total, "product_active")
            multiple = ticks(quote.order_multiple or quote.pack_size)
            self.model.add(total == multiple * self._var(0, cap // multiple, "multiples"))
            if quote.minimum_quantity is not None:
                self.model.add(total >= ticks(quote.minimum_quantity)).only_enforce_if(active)
            total_quantities.append((quote.unit, total))
            unit_activations[quote.unit].append(active)
            product_cap = extended(quote.unit_price_paise, cap)
            product_total = self._product_cost(quote, total, cap, product_cap)
            product_costs.append(product_total)
            shares = self._share(product_total, quantities, cap, product_cap)
            freight_cap = extended(quote.variable_delivery_paise_per_unit, cap)
            freight = self._divide(
                total * quote.variable_delivery_paise_per_unit + TICKS_PER_UNIT - 1,
                TICKS_PER_UNIT, freight_cap, "variable_freight",
            )
            freight_shares = self._share(freight, quantities, cap, freight_cap)
            for shop, quantity in quantities.items():
                shop_costs[shop].extend((shares[shop], freight_shares[shop]))
                weights[shop].append({
                    "quantity": quantity,
                    "weight": quantity * (quote.weight_grams_per_unit or 0),
                    "purchase_value": shares[shop],
                }[basis])
            weight_ceiling += {
                "quantity": cap, "weight": cap * (quote.weight_grams_per_unit or 0),
                "purchase_value": product_cap,
            }[basis]

        if basis == "quantity" and len(unit_activations) > 1:
            self.model.add(sum(
                self._active(sum(activations), "unit_active")
                for activations in unit_activations.values()
            ) <= 1)
        active = self._active(sum(total for _, total in total_quantities), "supplier_active")
        self.model.add(sum(product_costs) >= supplier.minimum_order_value_paise).only_enforce_if(active)
        if supplier.minimum_order_quantity is not None:
            self.model.add(sum(
                total for unit, total in total_quantities if unit == supplier.minimum_order_unit
            ) >= ticks(supplier.minimum_order_quantity)).only_enforce_if(active)
        weights = {shop: sum(terms) for shop, terms in weights.items()}
        for fee in (supplier.fixed_delivery_paise, supplier.platform_fee_paise):
            if fee:
                for shop, share in self._share(fee * active, weights, weight_ceiling, fee, fixed=fee).items():
                    shop_costs[shop].append(share)

    def _product_cost(self, quote, total, cap, cost_cap):
        if quote.discount_mode == "all_unit":
            bands = [(0, quote.unit_price_paise)] + [
                (ticks(tier.threshold), tier.unit_price_paise) for tier in quote.tiers
                if ticks(tier.threshold) <= cap
            ]
            active = []
            numerator = self._var(0, cap * quote.unit_price_paise, "merchandise_numerator")
            for index, (minimum, price) in enumerate(bands):
                tier = self.model.new_bool_var("price_tier")
                self.model.add(total >= minimum).only_enforce_if(tier)
                if index + 1 < len(bands):
                    self.model.add(total < bands[index + 1][0]).only_enforce_if(tier)
                self.model.add(numerator == total * price).only_enforce_if(tier)
                active.append(tier)
            self.model.add_exactly_one(active)
        else:
            numerator = total * quote.unit_price_paise
            previous = quote.unit_price_paise
            for tier in quote.tiers:
                threshold = ticks(tier.threshold)
                excess = self._var(0, max(0, cap - threshold), "incremental_units")
                self.model.add_max_equality(excess, [0, total - threshold])
                numerator += excess * (tier.unit_price_paise - previous)
                previous = tier.unit_price_paise
        return self._divide(numerator + TICKS_PER_UNIT - 1, TICKS_PER_UNIT, cost_cap, "merchandise")

    def _share(self, charge, weights, ceiling, charge_ceiling, *, fixed=None):
        if not charge_ceiling:
            return dict.fromkeys(weights, 0)
        if len(weights) == 1:
            return {next(iter(weights)): charge}
        denominator = self._var(1, max(1, ceiling), "weight_denominator")
        self.model.add_max_equality(denominator, [1, self._bounded(sum(weights.values()), ceiling, "weights")])
        prefix, prior, shares = 0, 0, {}
        keys = sorted(weights)
        for shop in keys[:-1]:
            prefix += weights[shop]
            if fixed is not None:
                # All weights are zero when the order is inactive.
                numerator = prefix * fixed
            else:
                numerator = self._var(0, charge_ceiling * ceiling, "weighted_charge")
                self.model.add_multiplication_equality(
                    numerator, [charge, self._bounded(prefix, ceiling, "prefix_weight")]
                )
            cumulative = self._divide(
                numerator, denominator, charge_ceiling, "cumulative_charge",
                numerator_cap=charge_ceiling * ceiling,
            )
            shares[shop] = cumulative - prior
            prior = cumulative
        shares[keys[-1]] = charge - prior
        return shares

    def _active(self, amount, name):
        active = self.model.new_bool_var(name)
        self.model.add(amount >= 1).only_enforce_if(active)
        self.model.add(amount == 0).only_enforce_if(~active)
        return active

    def _var(self, low, high, name):
        if high > LIMIT:
            raise ValueError("procurement_model_exceeds_safe_integer_range")
        return self.model.new_int_var(low, high, name)

    def _bounded(self, expression, ceiling, name):
        var = self._var(0, ceiling, name)
        self.model.add(var == expression)
        return var

    def _divide(self, numerator, denominator, ceiling, name, *, numerator_cap=None):
        bound = numerator_cap if numerator_cap is not None else (ceiling + 1) * denominator
        var = self._var(0, ceiling, name)
        self.model.add_division_equality(var, self._bounded(numerator, bound, "numerator"), denominator)
        return var

    def exclude(self, quantities):
        variables, values = [], []
        for key, (variable, pack) in self.variables.items():
            variables.append(variable)
            values.append(quantities.get(key, 0) // pack)
        self.model.add_forbidden_assignments(variables, [values])

    def solve(self, deadline: float, seed: int, *, exact_basket: bool = False) -> Outcome:
        from ortools.sat.python import cp_model

        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        solver.parameters.random_seed = seed

        def run():
            remaining = deadline - perf_counter()
            if remaining <= 0:
                return "UNKNOWN"
            solver.parameters.max_time_in_seconds = remaining
            return solver.status_name(solver.solve(self.model))

        def extract(status, primary, secondary):
            if status not in {"FEASIBLE", "OPTIMAL"}:
                return Outcome(status, primary, secondary)
            return Outcome(status, primary, secondary, {
                key: solver.value(var) * pack for key, (var, pack) in self.variables.items()
                if solver.value(var)
            }, solver.value(self.expense))

        if exact_basket:
            self.model.minimize(self.expense)
            status = run()
            return extract(status, None, status)

        self.model.maximize(self.fulfillment)
        first = run()
        incumbent = extract(first, first, None)
        if first != "OPTIMAL":
            return incumbent
        target = solver.value(self.fulfillment)
        # Use a clone so a fairness exclusion can restart both objectives.
        primary_model = self.model
        self.model = primary_model.clone()
        try:
            self.model.add(self.fulfillment == target)
            self.model.minimize(self.expense)
            second = run()
            if second == "UNKNOWN":
                incumbent.status, incumbent.secondary = "FEASIBLE", second
                return incumbent
            return extract(second, first, second)
        finally:
            self.model = primary_model
