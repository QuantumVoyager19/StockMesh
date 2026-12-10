from collections import Counter, defaultdict
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count
from typing import Callable

from stockmesh.simulation.world import DAY, Demand, World


@dataclass
class Lot:
    quantity: int
    cost: int
    expiry_day: int
    acquired_day: int

    def take(self, amount: int):
        cost = self.cost * amount // self.quantity
        self.quantity -= amount
        self.cost -= cost
        return Lot(amount, cost, self.expiry_day, self.acquired_day)


@dataclass(frozen=True)
class Order:
    shop: int
    product: int
    supplier: str
    quantity: int
    merchandise: int
    freight: int
    fee: int = 0

    @property
    def cost(self):
        return self.merchandise + self.freight + self.fee


class Cancelled(RuntimeError):
    pass


class Twin:
    def __init__(self, world: World):
        self.world = world
        self.at = 0
        self.products = {item.id: item for item in world.products}
        self.shops = {item.id: item for item in world.shops}
        self.suppliers = {item.id: item for item in world.suppliers}
        self.supply = {(row.day, row.supplier, row.product): row for row in world.supply}
        self.capacity = {key: row.capacity for key, row in self.supply.items()}
        self.batches = defaultdict(list)
        self.protected = {}
        self.reserved = Counter()
        self.ordered = Counter()
        self.supplier_receipts = Counter()
        self.history = {}
        self.last_positive_sale = {}
        self.cash = {shop.id: shop.opening_cash for shop in world.shops}
        self.earmarked = Counter()
        self.commitments = {}
        self.in_transit = {}
        self.inbound = Counter()
        self.stock_journal = []
        self.cash_journal = []
        self.demand_journal = []
        self.statistics = Counter()
        self.counts = Counter()
        self.zero_since = {}
        self.queue = []
        self.sequence = count()
        self.ids = count(1)
        for row in world.opening:
            key = row.shop, row.product
            self.protected[key] = row.reserved
            self.history[key] = {-len(row.history) + i: (qty, 0) for i, qty in enumerate(row.history)}
            self.last_positive_sale[key] = max((d for d, (sold, _) in self.history[key].items() if sold), default=None)
            if row.quantity:
                self.batches[key].append(Lot(row.quantity, row.quantity * self.products[row.product].reference_cost,
                                             row.expiry_day, 0))
            if row.quantity == row.reserved:
                self.zero_since[key] = 0
            self.stock_journal.append((0, "opening", key, row.quantity))

    @property
    def day(self):
        return self.at // DAY

    def stock(self, key):
        return sum(lot.quantity for lot in self.batches[key])

    def available(self, key):
        return self.stock(key) - self.protected[key] - self.reserved[key]

    def available_cash(self, shop):
        return self.cash[shop] - self.earmarked[shop]

    def expiry(self, key):
        return min((lot.expiry_day for lot in self.batches[key]), default=None)

    def call_at(self, when: int, action: Callable, *args):
        if when < self.at:
            raise ValueError("Cannot schedule an event in the past")
        heappush(self.queue, (when, next(self.sequence), action, args))

    def run(self, policy, *, cancelled=lambda: False, day_finished=lambda: None):
        for day in range(self.world.scenario.days):
            start = day * DAY
            self.call_at(start, self.expire)
            self.call_at(start + 8 * 3600, policy, self)
            self.call_at(start + DAY - 1, day_finished)
        for request in self.world.demand:
            self.call_at(request.second, self.sell, request)
        until = self.world.scenario.days * DAY
        while self.queue and self.queue[0][0] < until:
            if cancelled():
                raise Cancelled("Experiment cancelled")
            self.at, _, action, args = heappop(self.queue)
            action(*args)
        self.at = until
        return self.validate()

    def _stock_state(self, key):
        if self.available(key):
            if key in self.zero_since:
                self.statistics["stockout_seconds"] += self.at - self.zero_since.pop(key)
        elif key not in self.zero_since:
            self.zero_since[key] = self.at
            self.counts["stockout_episodes"] += 1

    def _movement(self, kind, key, amount):
        self.stock_journal.append((self.at, kind, key, amount))
        self._stock_state(key)

    def _cash(self, shop, kind, amount):
        if self.cash[shop] + amount < 0:
            raise AssertionError("Cash would become negative")
        self.cash[shop] += amount
        self.cash_journal.append((shop, kind, amount))

    def commit(self, key, shop: int, cost: int):
        if key in self.commitments:
            raise ValueError("Duplicate spending commitment")
        if cost < 0 or cost > self.available_cash(shop):
            return False
        self.commitments[key] = (shop, cost)
        self.earmarked[shop] += cost
        return True

    def release(self, key):
        shop, cost = self.commitments.pop(key)
        self.earmarked[shop] -= cost

    def remove(self, key, amount: int, *, reserved=False):
        if amount <= 0 or (self.reserved[key] if reserved else self.available(key)) < amount:
            raise ValueError("Insufficient usable stock")
        lots = self.batches[key]
        lots.sort(key=lambda row: (row.expiry_day, row.acquired_day))
        remaining, collected = amount, []
        while remaining:
            lot = lots[0]
            take = min(remaining, lot.quantity)
            collected.append(lot.take(take))
            if lot.quantity == 0:
                lots.pop(0)
            remaining -= take
        if reserved:
            self.reserved[key] -= amount
        return collected

    def sell(self, demand: Demand):
        key = demand.shop, demand.product
        served = min(demand.quantity, self.available(key))
        if served:
            lots = self.remove(key, served)
            revenue = served * self.products[demand.product].retail
            self._cash(demand.shop, "retail", revenue)
            self._movement("sale", key, -served)
            self.statistics["retail_revenue_paise"] += revenue
            self.statistics["retail_cogs_paise"] += sum(row.cost for row in lots)
            self.last_positive_sale[key] = self.day
        missed = demand.quantity - served
        self.demand_journal.append((demand.second, key, demand.quantity, served))
        observed = self.history[key].get(self.day, (0, 0))
        self.history[key][self.day] = (observed[0] + served, observed[1] + (missed if demand.recorded else 0))
        self.counts["requested"] += demand.quantity
        self.counts["served"] += served
        if demand.quantity:
            self.counts["demand_events"] += 1
        if missed:
            self.counts["stockout_events"] += 1

    def expire(self):
        for key, lots in self.batches.items():
            expired = [row for row in lots if row.expiry_day <= self.day]
            if not expired:
                continue
            self.batches[key] = [row for row in lots if row.expiry_day > self.day]
            if self.stock(key) < self.reserved[key]:
                raise AssertionError("A protected shipment reservation expired before dispatch")
            self.protected[key] = min(self.protected[key], self.stock(key) - self.reserved[key])
            lost = sum(row.quantity for row in expired)
            self._movement("expiry", key, -lost)
            self.counts["expired"] += lost
            self.statistics["wastage_cost_paise"] += sum(row.cost for row in expired)

    def place(self, order: Order):
        key = self.day, order.supplier, order.product
        if (order.supplier not in self.suppliers or order.quantity < self.world.scenario.supplier_moq
                or min(order.merchandise, order.freight, order.fee) < 0 or order.quantity > self.capacity.get(key, 0)):
            return False
        identifier = "po", next(self.ids)
        if not self.commit(identifier, order.shop, order.cost):
            return False
        self.capacity[key] -= order.quantity
        self.track_order(order)
        supplier, slot = self.suppliers[order.supplier], self.supply[key]
        planned = (self.day + supplier.lead_days) * DAY + 10 * 3600
        actual = max(self.at + 1, planned + slot.delay_days * DAY)
        self.call_at(actual, self.finish_order, identifier, order, slot.cancelled, planned)
        return True

    def track_order(self, order: Order):
        key = order.shop, order.product
        self.inbound[key] += order.quantity
        self.ordered[order.product] += order.quantity

    def finish_order(self, identifier, order, cancelled, promised):
        self.release(identifier)
        key = order.shop, order.product
        self.inbound[key] -= order.quantity
        self.counts["supplier_outcomes"] += 1
        if cancelled:
            self.counts["supplier_cancellations"] += 1
            return
        self.receive_order(order)
        self.counts["on_time"] += self.at <= promised

    def receive_order(self, order, *, managed=False):
        key = order.shop, order.product
        self.batches[key].append(Lot(order.quantity, order.merchandise,
                                     self.day + self.products[order.product].shelf_days, self.day))
        self._cash(order.shop, "procurement", -order.merchandise)
        self._cash(order.shop, "freight", -order.freight)
        self._cash(order.shop, "platform", -order.fee)
        self._movement("managed_supplier_receipt" if managed else "supplier_receipt", key, order.quantity)
        self.supplier_receipts[order.product] += order.quantity
        self.counts["supplier_deliveries"] += 1

    def dispatch_peer(self, identifier, source, destination, product, quantity, value, freight, fee, arrival):
        key = source, product
        if (identifier in self.in_transit or source == destination or quantity <= 0 or min(value, freight, fee) < 0
                or self.available(key) < quantity or self.expiry(key) * DAY <= arrival):
            return False
        if not self.commit(identifier, destination, value + freight + fee):
            return False
        self.reserved[key] += quantity
        self.start_peer(identifier, source, destination, product, quantity, value, freight, fee)
        self.call_at(arrival, self.finish_peer, identifier)
        return True

    def start_peer(self, identifier, source, destination, product, quantity, value, freight, fee):
        key = source, product
        lots = self.remove(key, quantity, reserved=True)
        self._movement("transfer_out", key, -quantity)
        self.in_transit[identifier] = (source, destination, product, lots, value, freight, fee)

    def finish_peer(self, identifier):
        source, destination, product, lots, value, freight, fee = self.in_transit.pop(identifier)
        self.release(identifier)
        key = destination, product
        quantity = sum(row.quantity for row in lots)
        for lot in lots:
            if lot.expiry_day <= self.day:
                raise AssertionError("Transfer arrival must be before expiry")
        self.batches[key].extend(lots)
        self._movement("transfer_in", key, quantity)
        self._cash(source, "transfer", value)
        self._cash(destination, "transfer", -value)
        self._cash(destination, "freight", -freight)
        self._cash(destination, "platform", -fee)
        self.counts["successful_transfers"] += 1
        self.counts["redistributed"] += quantity

    def validate(self):
        posted = Counter()
        for _, _, key, amount in self.stock_journal:
            posted[key] += amount
        cash = Counter({row.id: row.opening_cash for row in self.world.shops})
        for shop, _, amount in self.cash_journal:
            cash[shop] += amount
        earmarked = Counter()
        for shop, amount in self.commitments.values():
            earmarked[shop] += amount
        for key in self.protected:
            if posted[key] != self.stock(key) or self.available(key) < 0:
                raise AssertionError(f"Inventory or reservation mismatch for {key}")
        if cash != self.cash or earmarked != self.earmarked or any(self.available_cash(key) < 0 for key in self.shops):
            raise AssertionError("Cash or committed budget did not reconcile")
        imbalance = Counter()
        for _, kind, key, amount in self.stock_journal:
            if kind not in {"transfer_in", "transfer_out"}:
                imbalance[key[1]] += amount
        for key in self.protected:
            imbalance[key[1]] -= self.stock(key)
        for _, _, product, lots, *_ in self.in_transit.values():
            imbalance[product] -= sum(row.quantity for row in lots)
        if any(imbalance.values()) or sum(amount for _, kind, amount in self.cash_journal if kind == "transfer"):
            raise AssertionError("Internal transfers did not conserve network stock or cash")
        if sum(requested for _, _, requested, _ in self.demand_journal) != self.counts["requested"]:
            raise AssertionError("Demand journal did not reconcile")
        return {"inventory": True, "reservations": True, "cash": True, "internal_transfers": True, "demand": True}
