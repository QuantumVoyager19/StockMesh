# StockMesh optimization-engine integration

StockMesh supplies inventory, demand, freshness, and provenance inputs.
[Phase 2 allocation](OPTIMIZATION.md#phase-2-allocation) uses these inputs
through `POST /admin/optimization/allocations` with `X-Admin-Token` and
returns capacity-constrained, read-only plans with expected economics.
[Phase 3 procurement](OPTIMIZATION.md#phase-3-collective-procurement) uses
Phase 2 remaining shortages, explicit supplier quotations, and shop budgets
through `POST /admin/optimization/procurement` with `X-Admin-Token`.
[Phase 4 logistics](OPTIMIZATION.md#phase-4-logistics-and-routing) uses
the Phase 2 and Phase 3 proposals to produce read-only pickup and delivery
routes through `POST /admin/optimization/logistics` with the same token.
[Phase 5 transaction execution](TRANSACTIONS.md) converts a freshly computed
plan into a separately approved internal transaction through
`POST /admin/execution/transactions`. It uses versioned shop approvals,
idempotent stock operations and verified handover.
[Phase 1 optimization](OPTIMIZATION.md) describes the read-only candidate
endpoint, policy inputs, and Python graph interface. Inventory movement
authority stays with the platform's approval and execution workflow.

## Network endpoint and authentication

```http
GET /admin/network/analysis?horizon_days=7
X-Admin-Token: <administrator-token>
```

The shared network endpoint requires the configured administrator token in
`X-Admin-Token`; shop bearer keys do not authorize this route. Keep the token
server-side and do not give it to the optimizer. In production, the platform
should proxy this read or issue a dedicated read-only integration credential.
The query accepts forecast horizons of 1, 7, 14, or 30 days.

The response contains:

- `shops`: full per-shop analysis reports.
- `products`: canonical-product aggregates and each shop's row.
- `recommendations`: flat, optimizer-ready shop-product rows. Prefer these
  for matching; aggregate totals are not proposed transfers.

Each recommendation exposes canonical product and shop IDs, coordinates,
physical and available inventory, incoming and overdue orders, backorders,
transferable surplus, shortage, procurement cost, selling price, predicted
demand, forecast/protection horizon, lead time, freshness, provenance,
actionability, and reasons for any block.

Live PostgreSQL-backed synthetic example captured on 2026-12-08. It shows a
fresh donor and a shortage shop for the same canonical product; the values are
from this local database and no transfer was executed.

```json
{
  "recommendations": [
    {
      "shop_id": 11,
      "shop_name": "[SYNTHETIC DEMO] Pune Donor Market",
      "city": "Pune",
      "latitude": 18.5204,
      "longitude": 73.8567,
      "shop_product_id": 10051,
      "canonical_product_id": 1001,
      "product_name": "Amul Taaza Milk 500 ml",
      "product_category": "dairy",
      "unit": "pack",
      "current_stock": 112.0,
      "reserved_stock": 6,
      "available_stock": 106.0,
      "confirmed_incoming_stock": 0,
      "overdue_purchase_stock": 0,
      "outstanding_backorders": 0,
      "procurement_cost": 27.0,
      "selling_price": 32.0,
      "predicted_demand": 58.72670555114746,
      "forecast_horizon_days": 7,
      "protection_period_days": 7,
      "replenishment_lead_time": 5,
      "safety_stock": 3.8045353904970964,
      "target_inventory": 62.531240941644555,
      "inventory_position": 106.0,
      "surplus": 43.468759058355445,
      "transferable_surplus": 43.0,
      "shortage": 0.0,
      "unmet_demand": 0.0,
      "forecast_method": "xgboost",
      "forecast_confidence": "high",
      "forecast_freshness": "fresh",
      "data_age_days": 0,
      "freshness_threshold_days": 2,
      "data_quality_flag": "synthetic_sample",
      "data_provenance": "synthetic",
      "transfer_allowed": true,
      "transfer_recommendation_status": "available",
      "actionable": true,
      "non_actionable_reasons": [],
      "as_of_date": "2026-12-08"
    },
    {
      "shop_id": 12,
      "shop_name": "[SYNTHETIC DEMO] Pune Shortage Market",
      "city": "Pune",
      "latitude": 18.5314,
      "longitude": 73.8446,
      "shop_product_id": 10054,
      "canonical_product_id": 1001,
      "product_name": "Amul Taaza Milk 500 ml",
      "product_category": "dairy",
      "unit": "pack",
      "current_stock": 2.0,
      "reserved_stock": 0.0,
      "available_stock": 2.0,
      "confirmed_incoming_stock": 11.0,
      "overdue_purchase_stock": 0.0,
      "outstanding_backorders": 0.0,
      "procurement_cost": 27.0,
      "selling_price": 32.0,
      "predicted_demand": 52.9938702583313,
      "forecast_horizon_days": 7,
      "protection_period_days": 7,
      "replenishment_lead_time": 5,
      "safety_stock": 3.846733390043415,
      "target_inventory": 56.84060364837471,
      "inventory_position": 13.0,
      "surplus": 0,
      "transferable_surplus": 0,
      "shortage": 43.84060364837471,
      "unmet_demand": 5.0,
      "forecast_method": "xgboost",
      "forecast_confidence": "high",
      "forecast_freshness": "fresh",
      "data_age_days": 0,
      "freshness_threshold_days": 2,
      "data_quality_flag": "synthetic_sample",
      "data_provenance": "synthetic",
      "transfer_allowed": true,
      "transfer_recommendation_status": "no_transferable_surplus",
      "actionable": true,
      "non_actionable_reasons": [],
      "as_of_date": "2026-12-08"
    }
  ]
}
```

The demo shop/product IDs and forecast values will change if the database is
recreated or the model is retrained. For a current response, query the endpoint.
Quantities use the shop-product `unit`; canonical package size and units are
available from `GET /shops/{shop_id}/catalog/products`. The optimizer must
check compatibility before matching units across shops.

## Recommendation field definitions

| Field | Type | Meaning |
| --- | --- | --- |
| `shop_id`, `shop_product_id` | integer | Shop and shop-specific product IDs |
| `canonical_product_id` | integer | Shared catalogue product identity |
| `latitude`, `longitude` | number or null | Shop coordinates for geographic matching |
| `unit` | string | Quantity unit used by this shop-product |
| `current_stock` | number | Physical stock on hand |
| `reserved_stock` | number | Stock committed to existing reservations |
| `available_stock` | number | Physical stock minus reserved stock |
| `confirmed_incoming_stock` | number | Unreceived confirmed order quantities expected within the fresh protection period |
| `overdue_purchase_stock` | number | Unreceived confirmed orders with expected dates on or before today; not counted as incoming |
| `outstanding_backorders` | number | Unfulfilled commitments subtracted from inventory position |
| `inventory_position` | number | Available stock + eligible incoming - backorders |
| `predicted_demand` | number | Forecast demand over `forecast_horizon_days` |
| `forecast_horizon_days` | integer | Horizon actually used, selected to cover the request and product lead time |
| `protection_period_days` | integer | Period used for inventory-position and shortage/surplus comparison |
| `safety_stock` | number | Statistical buffer under the current service-level policy |
| `target_inventory` | number | Predicted demand plus safety stock |
| `surplus`, `shortage` | number | Nonnegative difference of inventory position from target |
| `transferable_surplus` | number | Surplus limited by physically available, unreserved stock and the transfer freshness gate |
| `procurement_cost`, `selling_price` | number | Shop-specific unit costs/prices; not B2B transfer prices |
| `replenishment_lead_time` | integer | Supplier lead time in days |
| `unmet_demand` | number | Explicitly recorded unmet quantity in the recent 30-day history window |
| `forecast_method` | string | Forecast model or fallback method |
| `forecast_confidence` | string | Heuristic history-confidence category, not a calibrated probability |
| `forecast_freshness` | string | `fresh`, `stale`, `no_history`, or `future_dated` |
| `data_age_days` | integer or null | Calendar days from the latest sales/unmet record to today; negative indicates future-dated data |
| `freshness_threshold_days` | integer | Maximum demand-data age allowed for a fresh forecast (currently 2) |
| `data_quality_flag` | string | `low_history`, `synthetic_sample`, `mixed_synthetic_merchant`, or `merchant_history` |
| `data_provenance` | string | `no_data`, `synthetic`, `mixed_synthetic_merchant`, or `merchant` |
| `transfer_allowed` | boolean | Whether the local forecast freshness gate permits its transferable-surplus value |
| `transfer_recommendation_status` | string | `available`, `no_transferable_surplus`, or `blocked_*` |
| `actionable` | boolean | False when freshness or required integration fields (coordinates, unit, prices) are invalid |
| `non_actionable_reasons` | string[] | For example `stale`, `no_history`, `future_dated`, `missing_or_invalid_coordinates`, `missing_or_invalid_unit`, `invalid_pricing`, or `invalid_inventory_snapshot` |
| `as_of_date` | ISO date | Latest sale or unmet-demand observation used for this row |

A false `actionable` value means exclude the row from actionable matching.
Read `non_actionable_reasons`; do not infer safety from a zero quantity.
Synthetic records are useful for optimizer demonstrations only and must never
be treated as real-world inventory or executed as real transactions.

## Other endpoints

| Method and path | Authentication | Use |
| --- | --- | --- |
| `GET /health` | None | Database readiness |
| `GET /shops/{shop_id}/products` | Shop bearer key | Shop catalogue and stock |
| `GET /shops/{shop_id}/inventory/{shop_product_id}` | Shop bearer key | One inventory snapshot |
| `GET /shops/{shop_id}/sales` | Shop bearer key | Recent sales |
| `GET /shops/{shop_id}/analysis?horizon_days=7` | Shop bearer key | Full per-shop analysis |
| `GET /shops/{shop_id}/forecasts?horizon_days=7` | Shop bearer key | Daily forecasts |
| `GET /shops/{shop_id}/stock-recommendations?horizon_days=7` | Shop bearer key | Transfer-engine inputs for one shop |
| `GET /shops/{shop_id}/unmet-demand/analysis` | Shop bearer key | Recorded unmet-demand aggregation |
| `GET /shops/{shop_id}/alerts` | Shop bearer key | Active inventory alerts |
| `POST /shops/{shop_id}/alerts/refresh` | Shop bearer key | Manually refresh this shop's analysis, persisted forecasts, and alerts |
| `POST /admin/alerts/refresh` | Administrator token | Manually refresh all shops using the scheduled-job lease |
| `GET /shops/{shop_id}/exports/analysis?format=csv` | Shop bearer key | Shop-level integration export |
| `GET /admin/network/analysis?horizon_days=7` | Administrator token | Network-level integration response |
| `POST /admin/optimization/allocations` | Administrator token | Read-only allocation using greedy, Minimum Cost Flow, or CP-SAT |
| `POST /admin/optimization/procurement` | Administrator token | Read-only CP-SAT wholesale recommendations, individual comparisons, and residual shortages |
| `POST /admin/optimization/logistics` | Administrator token | Proposed vehicle routes, exact logistics shares and revised margins |
| `POST /admin/models/train` | Administrator token | Evaluate and persist a forecast model |
| `GET /admin/models/evaluation` | Administrator token | Model metadata and holdout metrics |

`GET /dashboard` serves the local demo. The page has a **Refresh analysis and
alerts** button; it requires the shop's bearer key. Scheduled analysis runs on
the configured interval (15 minutes by default). APScheduler limits each job
to one instance per process; a PostgreSQL lease prevents overlap across API
workers. Forecasts are upserted by product/date/horizon/method, and alerts use
a unique product/type/date key, so refreshes do not create duplicates.

## Sales CSV

`POST /shops/{shop_id}/sales/import` accepts multipart field `file`, maximum
10 MB. Required columns:

```csv
source_sku,sale_date,quantity_sold,unit,sales_amount
MILK-500,2026-12-08,3,pack,96.00
```

`unit` and `sales_amount` are optional. Dates are normalized to ISO
`YYYY-MM-DD`. Quantities and optional sales amounts must be finite and
nonnegative. Only compatible units are converted. Unknown SKUs, duplicate
product/date records, and invalid rows are quarantined under
`data/quarantine/`; partial imports return accepted and rejected counts.

## Inventory operations and unmet demand

`POST /shops/{shop_id}/inventory/{shop_product_id}/operations` accepts:

```json
{
  "operation": "sale",
  "quantity": "2",
  "idempotency_key": "pos-receipt-20261208-001",
  "note": "POS import"
}
```

Supported operations: `purchase`, `sale`, `adjustment`, `reserve`, `release`,
and `waste`. A sale/reservation cannot exceed unreserved stock. Reusing an
idempotency key with a different payload returns 409.

`POST /shops/{shop_id}/unmet-demand` requires positive requested quantity, a
fulfilled quantity between zero and requested, a timezone-aware timestamp,
and either a matched `shop_product_id` or `unresolved_product_name`. Fully
fulfilled requests are not unmet events. `confirmed_shared_id` deduplicates
only a merchant-confirmed shared event; similar text is not automatically
merged.

## Invoice OCR and voice input

The lightweight default API intentionally omits large OCR/audio dependencies.
Start the optional CPU media service with:

```powershell
docker compose --profile media up -d --build api-media
```

It shares PostgreSQL and shop API keys with the core API and is available at
`http://127.0.0.1:8001`. It includes PaddleOCR/PaddlePaddle, Whisper, and
FFmpeg. Initial OCR/Whisper use may download model weights. OCR is English
invoice text extraction; it is not guaranteed to correctly read low-quality,
rotated, handwritten, or non-English invoices. Whisper supports English and
Hindi request parameters here; that does not imply reliable recognition. In
local TTS smoke tests, English produced a plausible quantity but an ambiguous
product match, while Hindi was transcribed incorrectly. Accuracy with human
speakers, dialects, noise, and retail vocabulary is unmeasured. Every
invoice/audio result requires merchant review and explicit confirmation;
OCR/transcription never changes stock by itself. Use port 8001 for the optional
media runtime; the lightweight core image on port 8000 returns 503 for OCR or
audio inference when those optional dependencies are absent.

Generate synthetic media samples with
`python scripts/generate_media_samples.py` in the media container. The audio
samples are spoken by local text-to-speech and are not human merchant
recordings.

- `POST /shops/{shop_id}/invoices/scan` accepts PNG/JPEG/TIFF/PDF (20 MB max).
  It extracts names, quantities and prices, validates line totals/units, and
  adds catalogue suggestions. It creates a `pending_review` record only.
- `POST /shops/{shop_id}/invoices/manual` records a manual invoice as pending
  review when OCR cannot run.
- Both invoice paths require
  `POST /shops/{shop_id}/invoices/{invoice_import_id}/confirm` with manually
  checked shop product IDs, quantities, units, and optional unit costs.
  Duplicate file hashes and non-empty invoice numbers are rejected per shop.
- `POST /shops/{shop_id}/voice/parse` accepts
  `{"transcript":"Mere paas Amul milk ke bees packet bache hain."}`. It returns
  structured fields/suggestions, not a stock mutation.
- `POST /shops/{shop_id}/voice/transcribe` accepts multipart `file`, optional
  `language` (`en`/`hi`) and `task` (`transcribe`/`translate`).
- `POST /shops/{shop_id}/voice/confirm` requires
  `confirmed: true`, a shop product, explicit operation/quantity/unit, and an
  idempotency key before stock can change. Rule-based parse confidence is not
  calibrated and is not reported as a probability.

Use the shop API key in `Authorization: Bearer <shop-api-key>`. The
administrator token is required only for `/admin/*` paths. Never put either
secret in a URL, source file, exported sample, or public optimizer request.

## Error behavior and integration boundaries

Errors use a JSON `detail` field. Common statuses include `401` for missing or
invalid authentication, `403` for disabled operations, `404` for missing
resources, `409` for duplicate imports/idempotency conflicts, `413`/`415` for
unsupported size/type, `422` for invalid input, and `503` when an optional
runtime is unavailable.

The optimizer exposes pairwise proposals, network allocation plans, and
collective procurement and vehicle route recommendations. Procurement keeps
proposed transfers distinct from confirmed incoming orders. Logistics creates
traceable proposed shipments and reports missing physical or route evidence.
The platform retains actual dispatch, supplier execution, pricing negotiation
and transfer transaction authority. Apply any approved transfer
only through the platform's authorized workflow with source-stock checks and
idempotency keys.

## Phase 6 map and spatial API

Open `/dashboard/map` from the inventory dashboard. Administrator requests
under `/admin/geo` use the existing `X-Admin-Token` header. Shop requests
under `/shops/{shop_id}/geo` require a matching Bearer shop key. Use the
explicit admin preview with a Phase 4 `LogisticsRequest` for proposed layers.
The map status, businesses, heat, opportunities and transaction GETs query
existing tables and materialized analytics. Run the existing alert refresh
after applying migration `007` to initialize a populated database.
[Geospatial API, example GeoJSON and local integration](GEOSPATIAL.md)

## Phase 7 business analytics API

Use `GET /admin/analytics` for an authorized network report or
`GET /shops/{shop_id}/analytics` with a matching shop API key.
Section paths return a focused view, and the `reports/{name}.csv`
paths export the same filtered calculations. The browser interface is at
`/dashboard/analytics`. Period analytics keep stock, projected financials
and posted settlement distinct.
[Schemas, filters, reconciliation and demo](BUSINESS_ANALYTICS.md)

## Phase 8 digital twin

The independent synthetic simulation API is administrator-only:

- `GET /dashboard/simulation` serves the static experiment dashboard.
- `POST /admin/simulations` starts a bounded experiment (`202`; `409` while a
  worker is active; `422` for a request outside the resource budget).
- `GET /admin/simulations/{job_id}` reports persisted queue/run/cancel/failure
  state and completed day count.
- `POST /admin/simulations/{job_id}/cancel` requests cooperative cancellation.
- `GET /admin/simulations/{job_id}/report.json` and `.csv` download a completed
  result. Responses use private no-store caching.

The start body is `{ "experiment": { "scenario": { "days": 3, "shops": 2,
"products": 1 }, "seed": 42, "replications": 2,
"strategies": ["A", "B", "C", "D"], "allocation_solver": "cp_sat",
"search_seconds": 0.1, "ablations": true }, "sensitivity": null }`.
Scenario fields are validated and bounded by Pydantic. The optional sensitivity
object selects one supported factor and value. API work is capped at eight
replications, 30 days, .5 seconds per solver and a total 12,000
shop/product/day/strategy workload units; each worker has an eight-minute
wall-clock limit and only one worker may run across server processes. All
routes require `X-Admin-Token`. Results are synthetic, and worker DB URLs are
overridden with job-local SQLite files. See `SIMULATION.md` for metric and
strategy contracts and `EVALUATION_REPORT.md` for measured examples.

Status responses have this shape:

```json
{
  "id": "<experiment UUID>",
  "state": "queued | running | cancelling | cancelled | completed | failed",
  "completed_days": 0,
  "total_days": 24,
  "current_run": null,
  "error": null
}
```

A completed report JSON has top-level `synthetic`, `validated`, `config`,
`control`, `forecast_model`, `strategies`, `units`, `runs`, `summary`,
`paired_differences`, optional `sensitivity`, and `process_peak_rss_bytes`.
Each run carries strategy and seed, shared-world fingerprint, metric values,
solver diagnostics, inventory/financial validation and (for D) Phase 5–7
execution audit. Summary metrics carry `n`, `mean`, `median`, `stddev`, and
`ci95`; paired differences also include eligible `relative_change_pct`.
Unavailable values are JSON `null`. CSV exports include per-run and aggregate
values, units, synthetic provenance, confidence limits and sample count.
