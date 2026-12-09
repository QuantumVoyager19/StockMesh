# StockMesh 2.0 Phase 1 optimization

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
A future allocator must enforce shared node capacities. Minimum Cost Flow
needs suitable integer scaling and a linear per-unit objective. The edge
weight is a Phase 1 estimate at one quantity. Fixed freight charges need
explicit modeling, for example with CP-SAT edge activation variables. Later
collective procurement and route optimization can supply alternative costs,
delivery times, and route constraints without changing forecast generation.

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
