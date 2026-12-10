# Phase 7 business intelligence and impact analytics

## Launch the synthetic dashboard on Windows

From the repository root, use the existing development environment and a new workspace-local fixture directory. The fixture runs the existing Phase 1–5 services, records a simulated settlement, and refreshes the Phase 6 analytics snapshots.

```powershell
$fixture = ".venv/bi-demo-$PID"
python scripts/demo_geospatial.py $fixture --simulate-delivery
$env:DATABASE_URL = "sqlite:///$fixture/benchmark.sqlite"
$env:STOCKMESH_SPATIAL_BACKEND = 'haversine'
$env:STOCKMESH_ADMIN_TOKEN = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
python -m stockmesh.cli serve --host 127.0.0.1 --port 8000
```

Open [Business analytics](http://127.0.0.1:8000/dashboard/analytics), select Administrator and enter the token. Choose product `1001` to inspect the procurement, logistics, transaction, and demand measurements. Open the network map's completed transaction layer to compare the same stock movement. The synthetic data label and Phase 5 simulated-payment label come from the API. For a pre-execution comparison, create a separate fixture with the same command and omit `--simulate-delivery`.

## Architecture and data

The report service uses existing SQLite and PostgreSQL schemas through the same database adapter. Inventory reads use on-hand balances, inventory movements, purchase commitments and the Phase 6 `geo_analytics` read model. Historical demand uses sales, persisted forecasts and recorded unmet requests. Financial, procurement and logistics reports project versioned transaction snapshots, scoped Phase 5 lines, approval and custody events, and settlement entries. The report keeps a single committed snapshot per query using PostgreSQL repeatable-read read-only transactions or SQLite read transactions. The alert scheduler refreshes forecasts and geospatial snapshots. Analytics endpoints read the resulting records.

| Area | Module and source |
| --- | --- |
| SQL scope and bounded queries | `business_data.py` — scoped catalogue, period sales and unmet observations, movement aggregates, frozen plans, events and balances. |
| Inventory | `business_inventory.py` — current stock, available and reserved stock, custody quantities, incoming commitments, current valuation, turnover and age. |
| Demand | `business_demand.py` — sales, unmet demand, forecast accuracy and trend series. |
| Financials | `business_finance.py` — exact integer-paise reconciliation and projected versus recognized amounts. |
| Procurement | `business_procurement.py` — frozen supplier terms, comparable baskets and verified receipt performance. |
| Logistics | `business_logistics.py` — equivalent freight alternatives, route and custody statistics, verified handovers. |
| Transactions | `business_transactions.py` — proposal cohorts, distinct event counts, approvals, delivery and returns. |
| Sustainability | `business_sustainability.py` — recorded redistribution and waste, optional sourced environmental estimates. |
| Recommendations | `business_recommendations.py` — rules driven by freshness, shortage, inactivity, recurring unmet demand and saved comparisons. |
| Schemas, report and CSV | `business_schemas.py`, `business_common.py`, `business_report.py`, `business_exports.py`. |

## Metric definitions

### Financials and transfers

| Metric | Calculation and scope |
| --- | --- |
| B2B transfer value | Sum of posted product charges for peer-transfer lines within the selected period. Each line belongs to one transaction and appears once at network scope. This is internal transaction value. |
| Completed transfer revenue | Gross product charges for supplying-shop lines whose transaction group completed during the period. Credits that lack a charge type remain separately visible. |
| Posted obligations | Through period end, sum of product charges + agreed freight posted at dispatch + platform fees − credits. |
| Net payments and balances | Net payment = payments − refunds. Outstanding = max(0, obligation − net payment) for each line. Refund due = max(0, net payment − obligation). The network sums those line balances without offsetting one buyer's debt against another's overpayment. |
| Capital recovered | Product charge for a completed and fully settled transfer with no credit or refund. This measures the simulated product proceeds of qualifying peer transfers. Where the posting cannot be split between product and expenses, it is unavailable. |
| Supplying gross margin proxy | Product charge − accepted units × frozen catalogue procurement cost, rounded to the nearest paise. A lot-linked cost basis would be required to determine actual gross margin. |
| Receiving margin | Mean frozen projected retail margin across proposed, in-scope receiving transfer lines. Realized retail margin on transferred stock requires matching a sale to the receiving lot and its cost. Current sales store revenue and quantity without that linkage. |
| Procurement, freight and fees | Ledger product charges for external procurement, agreed freight charges posted at dispatch and platform fees accrued on accepted goods. These are distinct components of the obligation. Procurement expenses require a posted cost. |

Network retail sales use the recorded sales amount, separately from inter-shop turnover. Phase 5 settlements are simulated confirmations. Gross margin estimates carry no net-profit interpretation.

### Inventory

- Current value is each shop-product's on-hand quantity multiplied by its recorded catalogue procurement price, rounded to paise and summed. Available stock is on hand minus reserved. Product quantities are grouped by canonical ID and standardized unit. Confirmed incoming commitments may overlap shipment stock in transit, so the dashboard presents them independently.
- Turnover divides sale movements by the mean of period opening and closing stock. Inventory turnover across products uses current catalogue prices to weight the numerator and denominator. A product contributes only when an opening-stock movement exists and net ledger movements reconcile with current stock. Stock valuations and turnover are catalogue-cost proxies.
- Slow stock defaults to at least 30 days since a positive sale, and dead stock defaults to 90 days. Thresholds are configurable and require sale observations on at least 80% of the relevant lookback count and enough elapsed history. The age field measures sale inactivity. Blocked capital is current catalogue value of stock classified slow or dead. Missing sale coverage prevents classification.
- Days of coverage = available × selected horizon ÷ forecast demand. Safety stock coverage = available ÷ (saved target inventory − saved predicted demand). Severity = forecast shortage ÷ saved target. These rely on a fresh Phase 6 record whose stock and movement watermark still match. A zero denominator yields an unavailable ratio.
- Wastage uses recorded negative waste movements. The shop-product waste rate is waste ÷ (opening stock + positive movements). The network metric averages covered product rates, avoiding an aggregate of incompatible units. Dated lot balances and current inventory ageing by receipt are unavailable in the existing schema.

### Demand and accuracy

- Demand fulfilment is fulfilled quantity ÷ requested quantity in recorded unmet-demand events for the same canonical product and unit. This is an exception-event cohort. It excludes fully served sales without a matching request record. Recorded stockouts count events explicitly marked `out_of_stock`. Repeated unmet demand requires observations on more than one day. Unresolved product records cannot contribute to a product-specific quantity.
- Forecast accuracy takes the latest saved forecast for each shop-product window that was generated by the start of that window, before observing outcomes. A full daily sales outcome must be available throughout the window and the window must have closed. The comparison target is observed sales plus expressly recorded unmet demand. It is a lower bound where merchants omit missed demand. Forecasts with a later generation timestamp are excluded even if their as-of date is earlier.
- With predicted quantity `p` and observed outcome `y`, MAE is `mean(|p−y|)`, RMSE is `sqrt(mean((p−y)²))`, WAPE is `sum(|p−y|)/sum(y)`, and percentage bias is `sum(p−y)/sum(y)`. Missing pairs and zero denominators remain unavailable. Eligible windows can overlap. Forecast trends average forecasts per window in each bucket. Observed sales and unmet demand trends sum within product and unit.
- The existing offline validation and holdout evaluation is still available to administrators through `GET /admin/models/evaluation`. Its synthetic results have their own provenance and should be read separately from ledger-backed operational accuracy. [Model evaluation](MODEL_REPORT.md)

### Procurement, logistics and transaction performance

- Procurement reports distinguish frozen requirements after proposed transfers, proposed purchases, local confirmation and verified accepted quantities. Whole-shop basket costs and savings use the saved Phase 3 independent alternative when all of that basket remains in scope and the recorded savings reconcile. Partial supplier or product selection can invalidate the baseline. Quote validity and discounted product terms come from the saved quotations. Supplier fulfilment uses accepted ÷ ordered quantity on due, locally confirmed lines of the same product and unit. Lead time is local supplier confirmation to verified complete acceptance. Voided orders are counted, and supplier-caused cancellations require attributable event reasons.
- Planned distance, route duration and weight utilization use saved Phase 4 results. Full-route totals require administrator scope and that every shipment on the route is in the filter. Shared freight is counted once per authorized paying line. Estimated savings are comparable planned independent charge minus the allocated consolidated charge, using the same shipments. Recorded travel duration measures dispatch to verified fulfilment. On-time rate is full acceptance by the approved deadline ÷ full acceptance with known deadline. Failed delivery rate uses due, dispatched lines with incomplete acceptance by period end. Damage, missing and returned quantities come from verified events.
- The conversion funnel counts distinct transaction groups created within the requested period and their approval, dispatch and completion stages. A separate completion metric counts transactions completed in the period regardless of creation date. A delivered group can contain lines with compensating returns or losses. Fully accepted shipment counts require the line's full original quantity. The underlying group state can be viewed independently. Status filters project the current group state. State counters that lack a recorded causal reason remain generic.

### Sustainability

The report counts verified redistributed quantity and recorded waste. Expiry-specific redistribution requires verified lots and dates. Environmental estimates require a full in-scope consolidated plan, an explicit equivalent independent distance and a source, and a separately sourced grams CO₂e/km factor. Estimated distance change = independent metres − consolidated metres. Estimated emissions change = distance change × factor ÷ 1,000. A negative result is an estimated increase. Vehicle, load, service level and system boundary must be comparable. Estimates have no measured uncertainty interval. No default factor, avoided waste or avoided-vendor-purchase coefficient is built in.

## API and exports

| Audience | Routes |
| --- | --- |
| Administrator with `X-Admin-Token` | `GET /admin/analytics`, `GET /admin/analytics/{section}`, `GET /admin/analytics/reports/{name}.csv` |
| Shop with matching `Authorization: Bearer <shop-key>` | `GET /shops/{shop_id}/analytics`, `GET /shops/{shop_id}/analytics/{section}`, `GET /shops/{shop_id}/analytics/reports/{name}.csv` |
| Dashboard | `GET /dashboard/analytics` |

Sections are `overview`, `finance`, `inventory`, `demand`, `procurement`, `logistics`, `transactions`, `sustainability` and `recommendations`. Export aliases additionally include `slow-moving`, `settlements` and `trends`. Filter query parameters include `start`, `end`, `shop_id`, `product_id`, `category`, `supplier`, `transaction_id`, `transaction_type`, `status`, `horizon`, `interval`, `compare_previous`, `slow_days`, `dead_days`, `limit` and `offset`. Date ranges are 1–92 inclusive UTC days, default 30. Weeks start on Monday. Product filters apply to stock and demand as well as execution. Supplier and transaction fields scope execution only. For a sourced environmental comparison send `transaction_id`, `independent_distance_m`, `distance_baseline_source`, `co2e_grams_per_km` and `factor_source` with an admin credential.

For example, `GET /admin/analytics/finance?product_id=1001` on the completed synthetic fixture returns a `BusinessReport`. This is an excerpt of one metric.

```json
{
  "key": "b2b_value",
  "label": "B2B transfer value",
  "value": "113100",
  "unit": "paise",
  "basis": "recorded",
  "status": "available",
  "provenance": ["execution_finance"],
  "coverage": {"observed": 2, "eligible": null, "observation": "shipment lines with ledger entries"}
}
```

Metrics include their time window or current-state basis, coverage, definition and provenance. Decimal quantities and exact paise are serialized as strings. `null` means unavailable or insufficient evidence. A recorded zero means no qualifying activity for a count or ledger total. The comparison feature requires the same metric and product/unit grouping, evidence in both equal-length periods and matching source labels. An open UTC day suppresses the difference and percentage. Metrics with earlier incomplete or missing records return no comparison value. Access to a shop's exports follows the same proof of identity as its JSON report.

CSV downloads run the same calculation and filters as the selected dashboard view. They include metric, detail, comparison and trend rows as appropriate, with dates, definitions and provenance. Trend buckets carry their end date. The chart labels clipped buckets and buckets ending on a still-open day as partial. Formula-like textual cells are escaped. Each download reads a fresh committed snapshot, so ledger activity between two requests can change the results.

## Dashboard and privacy

The dashboard uses static HTML, CSS and JavaScript with vendored Chart.js 4.5.1 and includes a textual view of chart data. The original inventory dashboard and Phase 6 map link to it. Credentials live in page memory. Filters are debounced, and newer requests abort superseded requests. It includes product, category, supplier, status and horizon filters, period comparison controls, a transaction conversion funnel, manual refresh, pageable records and CSV downloads. [Chart.js package and license](https://www.npmjs.com/package/chart.js/v/4.5.1)

Business reports enforce authorization before reading shop financials. Even on a related shipment, a supplying shop sees its own product selling value and its own margin estimate. Receiving-only freight, platform fees and payment entries follow the Phase 5 projection. Exact pooled routes and network performance require administrator access. Competitor neighbourhood data remains in the privacy-thresholded Phase 6 layers. Analytics responses set `Cache-Control: private, no-store`. Supplier quotations are summarized through validity and tier counts, and raw quotations, budgets and unrelated counterpart economics are absent from these responses.

## Verification and benchmark reproduction

```powershell
$env:DATABASE_URL = "sqlite:///.venv/pytest-bi-app-$PID.sqlite"
python -m pytest -q --basetemp ".venv/pytest-bi-$PID" -p no:cacheprovider
python scripts/benchmark_analytics.py --repeat 9
```

Set `STOCKMESH_TEST_ANALYTICS_POSTGRES_URL` to an empty disposable PostgreSQL database for the native analytics test. The existing execution and PostGIS regression variables also require distinct empty disposable databases. Set `STOCKMESH_GEO_TEST_CHROME` to a Chrome executable and put Node.js on PATH to run both offline browser smoke tests. For the PostgreSQL benchmark set `STOCKMESH_ANALYTICS_BENCH_DATABASE_URL` to a separate empty database and pass `--postgresql`.

The reporting window, cardinality and result pages are bounded. SQLite timestamp comparisons normalize offsets. PostgreSQL queries compare typed timestamps. Scoped queries reuse the existing product/date, event and settlement indexes. SQL aggregates movement totals, daily product sales, unmet observations, retail monetary totals and ledger sums. Forecast accuracy reads detailed outcomes only for products with eligible forecast windows. Section requests select the relevant modules. Narrow larger requests by dates, shop, product or category.

The final Windows regression run passed **206 tests** with three OR-Tools SWIG deprecation warnings. It covered the existing forecasting, inventory, optimizers, execution and geographical phases, native PostgreSQL 16.16 and PostGIS 3.5.3, and the Phase 6 and Phase 7 browser checks. The analytics browser test used the synthetic backend with local assets. It verified the post-settlement overview, Chart.js, filter changes, safely rendered business names, CSV access and the 420 px viewport.

The Pune scenario recorded 39 accepted peer-transfer packs and six accepted procurement packs on one route. Donor stock moved from 112 to 73 packs, and recipient stock moved from 2 to 47. The six-pack network increase reconciled to external procurement. The finance ledger recorded 113,100 paise in transfer product charges, 15,000 in procurement product charges, 352 in freight and 1,146 in platform fees. These summed to 129,598 paise in obligations and the same amount in simulated net payments, with zero outstanding. The saved independent-delivery comparison yielded estimated savings of 251 paise. The documented CLI served both Phase 6 and Phase 7 views against that same fixture and their values reconciled over HTTP.

### Measured report response times

The benchmark ran on Windows 11 with an Intel Core Ultra 5 225H, Python 3.14.5 and native PostgreSQL 16.16 via Psycopg's Python implementation. The two-shop fixture contains 1,080 sales rows and an actual simulated application lifecycle. The larger database adds 498 explicitly synthetic shops and contains 45,900 total sales rows. Both query the default 30-day window with weekly trends and a 30-record detail page. Medians are from nine local authenticated FastAPI TestClient requests after one warmup per row. The timings include the database connection and response serialization.

| Endpoint section | SQLite, 2 shops | PostgreSQL, 2 shops | SQLite, 500 shops | PostgreSQL, 500 shops |
| --- | ---: | ---: | ---: | ---: |
| Overview | 10.502 ms | 94.793 ms | 130.621 ms | 367.633 ms |
| Finance | 6.191 ms | 87.687 ms | 36.542 ms | 225.975 ms |
| Inventory | 4.894 ms | 72.056 ms | 85.453 ms | 308.746 ms |
| Demand | 5.186 ms | 68.997 ms | 74.571 ms | 230.731 ms |

Only the original Pune shops have execution history and alert snapshots in the scaled fixture. The figures measure increased synthetic shop and sales volume on this machine.

## Implementation boundary

Phase 7 observes persisted application records. Current schemas lack verified acquisition lot costs, reliable expiry-lot balances, customer-sale attribution to inbound stock, recorded trip distance, external settlement clearing, and durable records of every rejected or never-persisted optimization attempt. Historical operational improvements require a like-for-like baseline. Controlled counterfactual experiments and digital twin evaluation belong to Phase 8.

## Phase 7 files

| Area | Files |
| --- | --- |
| Metrics and reporting | The thirteen `business_*.py` modules under `src/stockmesh/analytics/` listed in the architecture table. |
| API | `src/stockmesh/api/business_routes.py` and router registration in `src/stockmesh/api/app.py`. |
| Static dashboard | `src/stockmesh/static/business-dashboard.html`, `business-dashboard.js`, `business-dashboard.css`, vendored `chartjs/` assets and license, links in `dashboard.html` and `network-map.html`, and package-data wiring in `pyproject.toml`. |
| Tests and benchmarking | `tests/test_business_analytics.py`, `tests/test_business_browser.py`, `tests/frontend/business_smoke.mjs`, reuse of the Chrome harness in `tests/frontend/geo_smoke.mjs`, and `scripts/benchmark_analytics.py`. |
| Documentation | `BUSINESS_ANALYTICS.md`, `ARCHITECTURE.md`, `INTEGRATION.md`, and `OPTIMIZATION.md`. |
