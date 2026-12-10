import csv
import hashlib
import json
import random
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from functools import cached_property
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from stockmesh.demo_data import INDIA_TZ, PRODUCTS, SHOPS, generate_fresh_demo_dataset


ANCHOR = date(2026, 1, 1)
DAY = 86_400


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    name: Literal["normal", "festival", "seasonal", "supplier_disruption", "expiry", "dead_stock",
                  "tight_budget", "high_freight", "low_participation", "forecast_error", "regional_imbalance"] = "normal"
    days: int = Field(default=7, ge=1, le=90)
    shops: int = Field(default=2, ge=2, le=100)
    products: int = Field(default=1, ge=1, le=len(PRODUCTS))
    participation: float = Field(default=1, ge=0, le=1)
    freight_paise_per_km: int = Field(default=50, ge=0, le=20_000)
    sourcing_radius_km: float = Field(default=8, gt=0, le=100)
    platform_fee_rate: Decimal = Field(default=Decimal("0.01"), ge=0, le=Decimal("0.25"), decimal_places=4)
    minimum_margin: Decimal = Field(default=Decimal("0.02"), ge=0, lt=1, decimal_places=4)
    supplier_moq: int = Field(default=1, ge=1, le=500)
    vehicle_capacity_packs: int = Field(default=160, ge=1, le=1000)
    forecast_multiplier: float = Field(default=1, ge=0, le=3)
    opening_budget_paise: int = Field(default=350_000, ge=0, le=100_000_000)

    @property
    def actual_budget(self) -> int:
        return min(self.opening_budget_paise, 14_000) if self.name == "tight_budget" else self.opening_budget_paise

    @property
    def freight_rate(self) -> int:
        return self.freight_paise_per_km * (10 if self.name == "high_freight" else 1)

    @property
    def participation_rate(self) -> float:
        return self.participation * (.35 if self.name == "low_participation" else 1)


StrategyName = Literal["A", "B", "C", "D"]


class Experiment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    scenario: Scenario = Field(default_factory=Scenario)
    seed: int = Field(default=42, ge=0, le=2**32 - 100)
    replications: int = Field(default=3, ge=1, le=24)
    strategies: tuple[StrategyName, ...] = ("A", "B", "C", "D")
    allocation_solver: Literal["cp_sat", "greedy", "minimum_cost_flow"] = "cp_sat"
    search_seconds: float = Field(default=.1, ge=.03, le=3, allow_inf_nan=False)
    ablations: bool = False

    @model_validator(mode="after")
    def cost_limit(self):
        if not self.strategies or len(set(self.strategies)) != len(self.strategies):
            raise ValueError("Choose distinct strategies")
        if self.ablations and "D" not in self.strategies:
            raise ValueError("Ablation requires strategy D")
        variants = len(self.strategies) + (3 if self.ablations else 0)
        if self.replications * variants * self.scenario.shops * self.scenario.products * self.scenario.days > 150_000:
            raise ValueError("Experiment exceeds the bounded work budget")
        return self


@dataclass(frozen=True)
class Product:
    id: int
    name: str
    retail: int
    reference_cost: int
    mean: float
    shelf_days: int


@dataclass(frozen=True)
class Shop:
    id: int
    name: str
    latitude: float
    longitude: float
    opening_cash: int


@dataclass(frozen=True)
class Supplier:
    id: str
    latitude: float
    longitude: float
    lead_days: int
    fixed_freight: int
    discount_min: int
    discount_rate: Decimal

    def quote(self, product: Product) -> int:
        return product.reference_cost + (50 if self.id == "regional" else 0)


@dataclass(frozen=True)
class Opening:
    shop: int
    product: int
    quantity: int
    reserved: int
    expiry_day: int
    history: tuple[int, ...]


@dataclass(frozen=True)
class Demand:
    second: int
    shop: int
    product: int
    quantity: int
    recorded: bool


@dataclass(frozen=True)
class Supply:
    day: int
    supplier: str
    product: int
    capacity: int
    delay_days: int
    cancelled: bool


@dataclass(frozen=True)
class World:
    scenario: Scenario
    seed: int
    products: tuple[Product, ...]
    shops: tuple[Shop, ...]
    suppliers: tuple[Supplier, ...]
    opening: tuple[Opening, ...]
    demand: tuple[Demand, ...]
    supply: tuple[Supply, ...]

    @cached_property
    def fingerprint(self) -> str:
        material = [self.scenario.model_dump(mode="json"), self.seed,
                    *([asdict(row) for row in group] for group in
                      (self.products, self.shops, self.suppliers, self.opening, self.demand, self.supply))]
        return hashlib.sha256(json.dumps(material, sort_keys=True, default=str).encode()).hexdigest()

    def participates(self, day: int, shop: int) -> bool:
        return stream(self.seed, "participation", day, shop).random() < self.scenario.participation_rate


def stream(seed, *name):
    value = hashlib.sha256(repr((seed, *name)).encode()).digest()
    return random.Random(int.from_bytes(value, "big"))


def simulation_day(second: int) -> date:
    return ANCHOR + timedelta(days=second // DAY)


def epoch(second: int) -> int:
    return int(datetime.combine(ANCHOR, time.min, tzinfo=INDIA_TZ).timestamp()) + second


def read_csv(path: Path):
    with path.open(encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


def build_world(config: Scenario, seed: int, fixture: Path) -> World:
    generate_fresh_demo_dataset(fixture, as_of_date=ANCHOR - timedelta(days=1), seed=seed)
    inventory = {(r["demo_key"], int(r["canonical_product_id"])): r for r in read_csv(fixture / "inventory.csv")}
    history = {}
    for row in read_csv(fixture / "historical_sales.csv"):
        key = row["demo_key"], int(row["canonical_product_id"])
        history.setdefault(key, []).append(int(row["quantity_sold"]))
    products = tuple(Product(r["canonical_product_id"], r["standard_name"],
                             int(Decimal(str(r["selling_price"])) * 100), int(Decimal(str(r["procurement_cost"])) * 100),
                             r["average_daily_demand"], (9, 28, 46)[index])
                     for index, r in enumerate(PRODUCTS[:config.products]))
    shops, opening, demand = [], [], []
    for index in range(config.shops):
        template = SHOPS[index % len(SHOPS)]
        shop = Shop(index + 1, f"[SYNTHETIC] Pune {index + 1}",
                    float(template["latitude"]) + .0025 * (index // 2 % 8),
                    float(template["longitude"]) + .0025 * (index // 16), config.actual_budget)
        shops.append(shop)
        for product in products:
            key = template["demo_key"], product.id
            row = inventory[key]
            quantity = int(row["current_stock"])
            if config.name == "dead_stock" and index % 2 == 0:
                quantity *= 2
            expiry = min(3, product.shelf_days) if config.name == "expiry" else product.shelf_days
            past = history[key]
            if config.name == "dead_stock" and index % 2 == 0:
                past = [*past[:-95], *([0] * 95)]
            opening.append(Opening(shop.id, product.id, quantity, int(row["reserved_stock"]), expiry, tuple(past)))
            rng = stream(seed, "demand", shop.id, product.id)
            for day in range(config.days):
                mean = product.mean * (1 if index % 2 == 0 else .9)
                if simulation_day(day * DAY).weekday() >= 5:
                    mean *= 1.15
                if config.name == "festival" and config.days // 3 <= day <= config.days // 3 + 2:
                    mean *= 2.25
                if config.name == "seasonal":
                    mean *= .65 if day < config.days / 2 else 1.45
                if config.name == "regional_imbalance":
                    mean *= .55 if index % 2 == 0 else 1.65
                if config.name == "dead_stock" and index % 2 == 0:
                    mean = 0
                total = max(0, round(rng.gauss(mean, max(1, mean ** .5 * .4)))) if mean else 0
                for hour, amount in ((11, total // 2), (17, total - total // 2)):
                    demand.append(Demand(day * DAY + hour * 3600, shop.id, product.id, amount, rng.random() < .8))
    suppliers = (
        Supplier("local", 18.519, 73.850, 0, 160, 25, Decimal("0.025")),
        Supplier("regional", 18.548, 73.871, 1, 230, 45, Decimal("0.04")),
    )
    supply = []
    for day in range(config.days):
        for supplier in suppliers:
            for product in products:
                rng = stream(seed, "supply", day, supplier.id, product.id)
                disruption = config.name == "supplier_disruption"
                supply.append(Supply(day, supplier.id, product.id,
                                     max(14, round(product.mean * config.shops * (1.6 if supplier.id == "local" else 1.1))),
                                     rng.randint(0, 2) if disruption else 0, disruption and rng.random() < .2))
    return World(config, seed, products, tuple(shops), suppliers, tuple(opening),
                 tuple(sorted(demand, key=lambda r: (r.second, r.shop, r.product))), tuple(supply))
