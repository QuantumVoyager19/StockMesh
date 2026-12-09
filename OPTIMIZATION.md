# StockMesh 2.0 inventory optimization

Phase 1 builds a directed graph of individually feasible inventory transfer
proposals. Each proposal is read-only and has status `pending_both_approvals`.
The endpoint neither records approvals nor reserves or moves inventory.

## Repository integration

`GET /admin/network/analysis?horizon_days=7` requires `X-Admin-Token`.
It delegates to `services.analysis.analyze_network_inventory(database, ...)`,
which runs the existing Pandas-backed per-shop analysis. Accepted horizons are
1, 7, 14, and 30 days. Per-product lead times can extend the effective horizon.
The optimizer uses the flat `recommendations` list. The response also contains
`shops` with full reports and `products` with canonical aggregates.

| Input fields on each recommendation | Use |
| --- | --- |
| `shop_id`, `shop_product_id`, `canonical_product_id`, `unit` | Identify both businesses and their inventory rows. Match by canonical product and normalized inventory unit. |
| `latitude`, `longitude` | Required finite coordinates in degrees within ±90 and ±180. |
| `current_stock`, `reserved_stock`, `available_stock`, `transferable_surplus`, `shortage` | Validate unreserved stock and bound the candidate quantity. |
| `procurement_cost`, `selling_price` | Required positive shop prices per inventory unit. The supplier's procurement cost and the recipient's selling price are used in the margin calculation. |
| `forecast_freshness`, `data_age_days`, `freshness_threshold_days`, `as_of_date`, `forecast_horizon_days`, `protection_period_days` | Verify current data independently of the freshness flag and carry the effective periods into each proposal. |
| `data_provenance`, `actionable`, `transfer_allowed`, `non_actionable_reasons` | Apply source restrictions and report blocked rows. Both sides must pass. |

The adapter accepts the direct service result or the decoded JSON response.
Missing and invalid fields are reported by field and validation error code.
Duplicate shop-product identities or duplicate shop/canonical-product pairs
are rejected. Rows without inventory snapshots are omitted by the upstream
analysis join and therefore cannot appear in the optimizer's diagnostics.
A row needs no fabricated values to become eligible.

The new endpoint uses the same service and database dependency as the network
endpoint, with no self-HTTP call or optimizer-specific SQL. Both SQLite and
PostgreSQL use the existing migration and inventory code.

## Call the candidate endpoint

`POST /admin/optimization/candidates` uses `X-Admin-Token` and a JSON policy.
Example for the fresh synthetic Pune fixture:

```json
{
  "horizon_days": 7,
  "sourcing_radius_km": 8,
  "transfer_quotes": {"1001": {"unit": "pack", "price_per_unit_inr": "29.00"}},
  "transport_base_inr": "0.00",
  "transport_per_km_inr": "1.00",
  "platform_fee_rate": "0.01",
  "minimum_supplier_margin": "0.01",
  "minimum_receiver_margin": "0.01",
  "include_demo_data": true
}
```

All economic policy fields and the radius are required. Rates are fractions
between 0 and 1, with `0.01` representing 1%. Each canonical product has at
most one quote per request, with a specified inventory unit and unit price.
A matching pair with no quote returns `missing_transfer_price`. A quote in
a different unit returns `transfer_quote_unit_mismatch`. All money is in INR.
The demo flag defaults to false. Opting in marks any proposal involving
synthetic or mixed provenance `demo_only: true`. No-history rows are excluded.

The response contains `candidates`, `rejected_rows`, and `rejected_pairs`.
Each candidate carries the typed supplier and recipient data, distance,
bounded quantity, economics, demo flag, and approval status. Monetary values,
rates, and quantities serialize as decimal strings. Rejected rows use a
zero-based index into the upstream list. Rejected pairs use the two shop-product
IDs and reason codes. Unrelated products are never compared. An empty set of
candidates is a valid result. Invalid policy requests return HTTP 422.

| Response field | JSON shape |
| --- | --- |
| `candidates[]` | `supplier` and `receiver` objects with the recommendation fields in the input table, `quantity` (decimal string), `distance_km` (number), `economics` (object), `demo_only` (boolean), and `status` (string, always `pending_both_approvals`) |
| `economics` | Decimal strings for `transfer_price_per_unit_inr`, `transfer_subtotal_inr`, `transport_cost_inr`, `platform_fee_inr`, `receiver_landed_cost_inr`, `supplier_profit_inr`, `receiver_profit_inr`, `supplier_margin`, and `receiver_margin` |
| `rejected_rows[]`, `rejected_pairs[]` | `row_index`, `supplying_shop_product_id`, and `receiving_shop_product_id` (each integer or null), plus `reasons` (array of strings). A row rejection supplies its index. A pair rejection supplies both IDs. |

The API publishes the complete request and response schemas in `/openapi.json`
and `/docs`. The request uses the object above. `horizon_days` defaults to
7 and `include_demo_data` defaults to false. The radius is a positive number.
`transfer_quotes` maps positive canonical product IDs to objects with a
recognized `unit` and a positive decimal `price_per_unit_inr` of at most two
decimal places. Freight inputs are nonnegative decimals with up to four decimal
places. Rates are decimals in the closed interval [0, 1] with up to six
decimal places. Unknown policy or quote fields are rejected.

## Geography, quantity, and margins

Angles are converted to radians. With latitudes φ, longitudes λ, and mean
Earth radius R = 6,371.0088 km, the Haversine distance is:

```text
a = sin²((φ₂ − φ₁)/2) + cos(φ₁) cos(φ₂) sin²((λ₂ − λ₁)/2)
d = 2R asin(sqrt(clamp(a, 0, 1)))
```

Distinct shops must share a canonical product, have compatible normalized units,
and be within the inclusive sourcing radius. The maximum candidate quantity is
the minimum of supplier transferable surplus, supplier available stock,
supplier current stock minus reservations, and recipient shortage. Round
down to whole units for indivisible goods and to 0.001 for divisible units.
Reject zero quantities. Freshness uses the observation date, where an age of
zero through two days is allowed subject to a stricter upstream threshold.

With quantity `q`, quoted unit price `p`, supplier procurement cost `c`,
recipient selling price `s`, platform rate `f`, and distance `d`:

```text
transfer subtotal = round(q × p)
freight = round(base charge + charge per km × d)
platform fee = round(transfer subtotal × f)
recipient landed cost = transfer subtotal + freight + platform fee
supplier profit = transfer subtotal − round(q × c)
recipient projected revenue = round(q × s)
recipient profit = recipient projected revenue − recipient landed cost
supplier margin = supplier profit / transfer subtotal
recipient margin = recipient profit / recipient projected revenue
```

Round each indicated INR line to the nearest paisa, half up. The recipient
pays freight and platform fees in this policy. A zero subtotal or projected
revenue after rounding, or a margin below either shop's threshold, blocks the
candidate. The recipient margin assumes resale of the full quantity at the
listed price. The recipient procurement cost is retained for comparison by
later procurement logic.

## Graph and next phases

`build_business_graph(network_payload, policy)` returns a NetworkX
`DiGraph` and the typed result. Vertices are keyed by globally unique
shop-product ID and carry the typed shop data. A feasible edge runs from
supplier to recipient with quantity capacity, distance, the typed candidate,
and weight equal to landed INR per unit at the proposed quantity.

Edges are alternatives and can compete for the same supply or shortage.
The [Phase 2 allocator](#phase-2-allocation) enforces shared capacities and
reprices each edge at its allocated quantity. Phase 1 edge weights are
estimates at the original candidate quantity.

Great-circle distance is a screening estimate. Road routes, delivery lead
time, vehicle capacity, taxes, expiry, cold chain, payment terms, and product
condition are unavailable in the current contract. A proposal remains subject
to verification of these details. The network response is built from separate
shop reads. A future approved execution workflow must check both approvals,
revalidate stock and reservations, and use transactional, idempotent inventory
operations.

## Verified synthetic example

A disposable SQLite run regenerated the existing Pune kirana fixture for
December 9, 2026 with seed 42 and the moving-average forecast. Its six
shop-product vertices produced one edge, `1 → 4`, for canonical milk product
`1001`. The other two same-product pairs reported `missing_transfer_price`.

- **Seeded database values** include supplier stock of 112 packs with 6
  reserved, supplier procurement cost of ₹27 per pack, and recipient selling
  price of ₹32 per pack. The coordinates were (18.5204, 73.8567) and
  (18.5314, 73.8446).
- **Derived values** include 106 available packs, 39 transferable packs,
  51.680515 packs of projected shortage, and a 1.767370 km great-circle
  distance. The forecast was fresh with a seven-day protection period.
  Quantity = floor(min(39, 106, 112 − 6, 51.680515)) = 39 packs.
- **Manually supplied parameters** were an 8 km radius, ₹0 base freight,
  ₹1/km, a 1% platform fee, 1% minimum margin for both shops, demo opt-in,
  and a quote of ₹29 per pack for the accepted case. The rejected case
  changed only the quote to ₹35.

| Calculation | ₹29 quote, accepted | ₹35 quote, rejected |
| --- | ---: | ---: |
| Transfer subtotal | 39 × 29 = ₹1,131.00 | 39 × 35 = ₹1,365.00 |
| Freight | round(0 + 1 × 1.767370) = ₹1.77 | ₹1.77 |
| Platform fee | 1% × 1,131 = ₹11.31 | 1% × 1,365 = ₹13.65 |
| Recipient landed cost | ₹1,144.08 | ₹1,380.42 |
| Supplier cost | 39 × 27 = ₹1,053.00 | ₹1,053.00 |
| Supplier profit and margin | ₹78.00 / ₹1,131.00 = 6.90% | ₹312.00 / ₹1,365.00 = 22.86% |
| Recipient projected revenue | 39 × 32 = ₹1,248.00 | ₹1,248.00 |
| Recipient profit and margin | ₹103.92 / ₹1,248.00 = 8.33% | −₹132.42 / ₹1,248.00 = −10.61% |
| Graph outcome | Capacity 39 and weight ₹1,144.08 / 39 = ₹29.33538 per pack | Edge excluded with `receiver_margin_below_minimum` |

## Changed files

| Path | Change |
| --- | --- |
| `src/stockmesh/optimization/__init__.py` | Declares the read-only optimization package |
| `src/stockmesh/optimization/schemas.py` | Typed recommendation rows, store roles, policy, quotes, economics, candidates, and diagnostics |
| `src/stockmesh/optimization/adapter.py` | Validates upstream rows and reports missing, invalid, stale, duplicate, or blocked inputs |
| `src/stockmesh/optimization/geography.py` | Computes great-circle distance from validated coordinates with NumPy |
| `src/stockmesh/optimization/profitability.py` | Calculates INR line items, profit, and margins with decimal rounding |
| `src/stockmesh/optimization/graph.py` | Matches store roles by product, filters pairs, and creates weighted directed edges |
| `src/stockmesh/api/app.py` | Administrator-only calculation endpoint |
| `pyproject.toml` | NetworkX and direct Pydantic declaration |
| `tests/test_optimization.py`, `tests/test_optimization_integration.py` | Pairwise calculations, input validation, and fresh synthetic SQLite and FastAPI integration |
| `ARCHITECTURE.md`, `INTEGRATION.md`, `OPTIMIZATION.md` | Architecture links, endpoint contract, and Phase 1 details |

## Test verification

The complete Windows Python 3.14 suite passed on December 9, 2026 with
**80 passed**, including the 61 existing tests and 19 Phase 1 cases. The
new SQLite cases exercised migration and seeding, the service and HTTP
contracts, administrator authorization, demo filtering, and identical
inventory and movement snapshots before and after candidate generation.
The existing forecast, alert, stock, purchase receipt, ingestion, and
idempotency tests also passed.

To rerun with an installed `.[dev]` environment in PowerShell, use a unique
workspace-local pytest directory and a separate database for API module
initialization:

```powershell
$env:DATABASE_URL = "sqlite:///.venv/pytest-app-$PID.sqlite"
.\.venv\Scripts\python.exe -m pytest -q --basetemp ".venv/pytest-phase1-$PID" -p no:cacheprovider
```

The managed sandbox denied access to directories created by pytest's Windows
ACL handling. The successful run used the workspace-local path outside that
sandbox. No forecast, inventory, database service, or migration source files
changed in Phase 1.

A separate live run used PostgreSQL **16.16** on a disposable loopback
instance and the existing Psycopg adapter. It applied PostgreSQL migrations
001–005, loaded the fixture's 1,080 sales, and verified that the optimizer API
matched the graph built from the network endpoint's JSON. The run accepted
the ₹29 quote, rejected the ₹35 quote, and confirmed identical inventory and
movement snapshots before and after. The test server was stopped afterward.
This was a native PostgreSQL check. The Docker Compose engine was unavailable
on the verification host.

## Phase 2 allocation

`POST /admin/optimization/allocations` requires `X-Admin-Token`. It feeds the
existing network snapshot into the Phase 1 graph and passes the resulting
eligible edges and store capacities to the selected solver. It recalculates
economics at the allocated quantity and validates the complete plan before
returning it. Both businesses must approve any eventual transfer. The endpoint
has no inventory, purchase-order, reservation, approval, or execution writes.

### Request and response

Example for the synthetic Pune fixture with a single milk quote:

```json
{
  "policy": {
    "horizon_days": 7,
    "sourcing_radius_km": 8,
    "transfer_quotes": {"1001": {"unit": "pack", "price_per_unit_inr": "29.00"}},
    "transport_base_inr": "0",
    "transport_per_km_inr": "0",
    "platform_fee_rate": "0.01",
    "minimum_supplier_margin": "0.01",
    "minimum_receiver_margin": "0.01",
    "include_demo_data": true
  },
  "solver": {"name": "cp_sat", "cp_sat_time_limit_seconds": 5, "random_seed": 0},
  "expected_sell_through": {"1001": "0.99"},
  "transport_per_unit_km_inr": "0.25"
}
```

The Phase 1 `policy`, `expected_sell_through` map, and the variable freight rate
are required. Use explicit zeroes for charges that do not apply. A missing
per-product transfer quote or sell-through assumption is reported and blocks
that candidate. All quotes, freight, fee rates, sell-through estimates and
profit floors in the example are manually supplied synthetic assumptions.

| Optional input | Meaning |
| --- | --- |
| `solver` | `greedy`, `minimum_cost_flow`, or default `cp_sat`. The CP-SAT wall-time budget defaults to 5 seconds, maximum 120. CP-SAT uses one worker and a configurable seed, default 0. |
| `product_rules` | Map canonical IDs to `lot_size`, `minimum_transfer`, `maximum_transfer`, `require_delivery_window`, and `require_expiry`. Limits are per donor–recipient shipment. Lot size defaults to one for indivisible units and 0.001 for divisible units. |
| `minimum_supplier_profit_inr_by_shop`, `minimum_receiver_profit_inr_by_shop` | Independent, absolute INR profit floors per active shipment, keyed by shop ID. An omitted shop has a zero floor, so loss-making shipments are excluded. The two Phase 1 percentage margin floors still apply. |
| `delivery_windows` | Array keyed by `supplying_shop_product_id` and `receiving_shop_product_id`. `transit_days` is required per entry. Optional `latest_arrival_date` and `expiry_date` are caller-supplied ISO dates. |

Arrival is the planning date plus transit days. It must be on or before the
latest arrival date and strictly before expiry when those cutoffs are supplied.
A cutoff required by a product rule blocks the edge when absent. Other missing
cutoffs appear in `diagnostics.unverified_delivery`. Use the earliest expiry
of all stock covered by a quote. Phase 2 has no batch-level expiry or transport
schedule data from the inventory database.

| Response field | Meaning |
| --- | --- |
| `solver`, `status` | Requested backend and verified solver outcome |
| `execution_time_ms`, `solver_time_ms` | Allocation-pipeline and solver wall time, excluding the API's upstream network query |
| `allocations` | Supplier and receiver snapshots, canonical product and shop IDs, unit, quantity, lot size, distance, optional arrival, explicit sell-through assumption, prices, freight, fees, expected profits and margins, demo flag, and pending approval status |
| `shortages`, `remaining_surplus` | Validated shop-product balances with initial, allocated, remaining and below-lot quantities. Rejected rows appear in diagnostics and are excluded from these balances. |
| `totals` | Fulfilled and unfulfilled quantity grouped by unit, transportation and fee totals, both parties' expected profits, and their combined incremental benefit |
| `diagnostics` | Eligible edge count, primary and secondary solver status, rejected rows and pairs, missing delivery evidence, and solver messages |

Snapshot objects retain observation dates, freshness, age, and provenance for
both shops. Quantities and money use decimal strings in JSON. FastAPI publishes
the full `AllocationRequest` and `AllocationResult` schemas under `/openapi.json`
and `/docs`. Invalid request fields return 422. Solver limitations or failures
use the response's explicit status and diagnostics.

Selected fields from the single-quote synthetic response:

```json
{
  "solver": "cp_sat",
  "status": "OPTIMAL",
  "allocations": [{
    "supplier": {"shop_id": 1, "canonical_product_id": 1001, "forecast_freshness": "fresh"},
    "receiver": {"shop_id": 2, "canonical_product_id": 1001, "data_provenance": "synthetic"},
    "quantity": "39",
    "economics": {
      "transfer_price_per_unit_inr": "29",
      "transport_cost_inr": "17.16",
      "platform_fee_inr": "11.31",
      "expected_supplier_profit_inr": "78",
      "expected_receiver_profit_inr": "76.05",
      "expected_incremental_benefit_inr": "154.05"
    },
    "demo_only": true,
    "status": "pending_both_approvals"
  }]
}
```

### Model, scaling, and economics

Each directed edge `e` connects distinct shops with the same canonical product
and normalized unit. Its integer variable `x[e]` counts lots of size `L[p]`.
The donor's sum of outgoing lots and the recipient's sum of incoming lots are
bounded by their respective available safe surplus and projected shortage
divided by lot size, rounded down. The existing Phase 1 surplus already
protects safety stock, and the donor capacity is additionally capped by
physical stock minus reservations. An edge upper bound combines the Phase 1
cap, configured maximum, and both endpoint capacities.

The model represents stock in thousandths of the inventory unit. Indivisible
units accept whole-unit lot sizes. Fractional quantities and computed shortages
remain in the balances at source precision. `below_lot_quantity` makes explicit
the quantity that cannot form another lot. A requested minimum rounds **up**
to a full lot and a maximum rounds **down**.

Let `q` be allocated inventory units and `d` the Phase 1 Haversine distance.
Define the following integer-paise coefficients, with half-up rounding:

```text
P = transfer price per inventory unit
C = donor procurement cost per inventory unit
R = recipient retail price × expected fraction sold, rounded per inventory unit
V = variable freight rate × d, rounded per inventory unit
F = P × platform fee rate, rounded per inventory unit
B = base shipment charge + shipment per-km charge × d, rounded once
```

Then expected seller profit is `q(P − C)` and expected buyer profit is
`q(R − P − V − F) − B` for an active shipment. Supplier margin uses transfer
subtotal as denominator and buyer margin uses expected retail revenue.
Combining the businesses cancels the internal transfer payment. The combined
objective contribution is `q(R − C − V − F) − B`. The platform fee leaves the
two merchants' combined accounts and is counted once. Freight combines
the Phase 1 shipment charge and the separate quantity-dependent charge.
The fixed charge is applied once to each active edge. The calculation assigns
zero revenue to the unsold fraction. It assumes no salvage, no tax, and no
displacement of the recipient's existing sales. These are expected economics,
conditional on an executed transfer, and no profit is realized by this API.

Model coefficients multiply paise per unit by integer quantity ticks.
This yields milli-paise for exact fractional-unit comparisons without
rounding each lot's extended amount to a paisa. Returned estimates may
therefore contain fractions of a paisa. No settlement rounding is performed.
Large models that would exceed a conservative signed integer bound are
rejected explicitly. Profit floors and margins yield edge-specific minimum
lot counts through linear inequalities. The final validator recomputes
shipment economics, checks edge membership and lot bounds, and checks total
incoming and outgoing quantities against the original capacities.

### Solver behavior

| Solver | Formulation and guarantees |
| --- | --- |
| Greedy | Stable sort by expected combined benefit per unit at each edge's full size, then by the two shop-product IDs. Walk once and allocate the largest remaining feasible shipment. Returns `FEASIBLE`. It can use up capacity needed by another recipient. |
| Minimum Cost Flow | Source → donor shop-product → recipient shop-product → sink with integer lot capacities. OR-Tools `solve_max_flow_with_min_cost()` maximizes shipped lots even when supply and demand differ. Product components have independent capacities and common lot sizes within each component, so this also maximizes fulfilled units per product. Edge cost is negative expected net benefit per lot, equivalent to minimizing variable freight and other costs minus expected benefit. It supports linear variable costs, maximum transfer bounds, and prefiltered eligibility. A fixed shipment charge or effective minimum above one lot returns `UNSUPPORTED_CONSTRAINTS`. The backend has no configured solve-time limit in this interface. |
| CP-SAT | Uses integer lot variables and binary activation with `min[e] × active[e] ≤ x[e] ≤ max[e] × active[e]`. First maximize fulfilled quantity ticks. Then fix that total and maximize combined expected net benefit. Quantities of different units are not combined in reported totals. The model's unweighted tick score is separable by product under current independent capacities. |

CP-SAT shares one time budget between both passes. A feasible incumbent with
unproven primary optimality returns `FEASIBLE` and skips the secondary search.
If the secondary search hits the deadline without an incumbent, the primary
plan is returned as `FEASIBLE` with the explicit secondary `UNKNOWN` status.
`OPTIMAL` means both stages were solved to optimality. `INFEASIBLE`,
`MODEL_INVALID`, `UNKNOWN` without an incumbent, unsupported constraints,
backend exceptions, and failed solution validation produce no allocations.
No solver is substituted automatically. The all-zero allocation is feasible
for the supported models, so empty candidate sets report `no_eligible_edges`.

Phase 1 still screens out edges before allocation, even if a different
economic model might make them viable. Network snapshots are assembled from
multiple reads, and delivery evidence is supplied by the caller. Future
execution must revalidate those facts and obtain both approvals. Basic flow
does not model activation charges, cross-product freight consolidation,
multi-lot minimums, shared vehicles, or linked shipments.

### Install, test, and benchmark

OR-Tools is installed with the core package. Python 3.10–3.13 uses OR-Tools
9.14, which supports the media image's NumPy 1.x constraint. Python 3.14+
uses OR-Tools 9.15. The application and database launch instructions are
unchanged. Example PowerShell verification:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
$env:DATABASE_URL = "sqlite:///.venv/pytest-allocation-app-$PID.sqlite"
.\.venv\Scripts\python.exe -m pytest -q --basetemp ".venv/pytest-allocation-$PID" -p no:cacheprovider
.\.venv\Scripts\python.exe scripts/benchmark_allocation.py --repeat 10 --temp-parent .venv
```

The benchmark regenerates the Pune fixture at a fixed date with seed 42,
uses the existing moving-average analysis and an isolated SQLite database,
and compares all solvers on identical linear costs. A second scenario
derives a four-shop topology from the fixture with competing donors.
It warms solver imports and reports median optimizer and solver timings
across repeated runs.

Windows Python 3.14 / OR-Tools 9.15.6755 results, ten timed runs per case:

| Scenario | Solver | Status | Fulfilled packs | Unfulfilled packs | Freight INR | Seller / buyer expected profit INR | Combined benefit INR | Median solver / total ms |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Pune fixture | Greedy | FEASIBLE | 69 | 25.359 | 30.36 | 201 / 177.72 | 378.72 | 0.043 / 1.427 |
| Pune fixture | Minimum Cost Flow | OPTIMAL | 69 | 25.359 | 30.36 | 201 / 177.72 | 378.72 | 0.209 / 2.048 |
| Pune fixture | CP-SAT | OPTIMAL | 69 | 25.359 | 30.36 | 201 / 177.72 | 378.72 | 3.790 / 5.655 |
| Competing shops | Greedy | FEASIBLE | 4 | 4 | 1.04 | 8 / 8.52 | 16.52 | 0.045 / 1.257 |
| Competing shops | Minimum Cost Flow | OPTIMAL | 8 | 0 | 6.32 | 16 / 12.80 | 28.80 | 0.170 / 1.321 |
| Competing shops | CP-SAT | OPTIMAL | 8 | 0 | 6.32 | 16 / 12.80 | 28.80 | 4.279 / 5.910 |

On the competing-shop graph, the most attractive greedy edge consumed
the only donor able to serve one recipient. The exact solvers chose two
alternate edges to fill all eight packs. The higher freight accompanied
more coverage. Timing depends on machine, graph, and constraints.
The identical exact results here reflect a linear-cost case. The tests also
exercise a fixed-charge case where CP-SAT can improve on greedy and flow
reports unsupported constraints.

The complete Windows suite passed with **119 tests**, including the 80
existing cases. Verification used the workspace-local SQLite and pytest
paths above, with no test failures or warnings.

PostgreSQL 16.16 verification used a disposable loopback cluster, applied all
five existing migrations, and seeded 1,080 synthetic sales. All three
authenticated Phase 2 calls returned the same 39-pack plan in the single-quote
example. Inventory and movement records were identical before and after.
The server was stopped afterward. Docker Compose and the Python 3.11/3.12
images were not exercised in this run.
