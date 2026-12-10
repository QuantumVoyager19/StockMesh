# StockMesh subsystem architecture

## Request and data flow

```text
Shopkeeper / StockMesh integration
        |
        v
FastAPI routes and Pydantic validation
        |
        +--> hashed shop API key --> shop ownership check
        |
        +--> ingestion --> CSV validation / product matching / OCR / voice parsing
        |
        +--> services --> transactional inventory ledger / unmet demand / analysis
        |
        v
SQLite demo or PostgreSQL (DB-API; migrations under db/migrations/)
        |
        +--> Pandas features --> moving average / Random Forest / XGBoost
        +--> safety stock, shortage, surplus, and alerts
        +--> JSON/CSV integration reports
```

The Python package lives under `src/stockmesh/`. Files are grouped by the
responsibility they serve; the implementation avoids a large framework layer
so each stage can be read and tested independently.

## Main modules

| Path | Responsibility |
| --- | --- |
| `api/app.py` | FastAPI application, tenant/admin authorization hooks, endpoint wiring, error mapping, and APScheduler lifecycle |
| `api/schemas.py` | Pydantic request validation and request shapes |
| `db/database.py` | Small DB-API wrapper, SQLite demo configuration, and project data paths |
| `db/migrate.py` | Applies versioned SQLite/PostgreSQL SQL migrations |
| `db/seed.py` | Loads the labelled synthetic fixtures without clearing an existing database |
| `db/seed_fresh_demo.py` | Adds a separate, dated synthetic network demo without replacing existing shops/data |
| `demo_data.py` | Reproducible two-shop demand/inventory/PO dataset generator |
| `ingestion/csv_loader.py` | CSV headers, row validation, normalization, and row-level rejection details |
| `services/csv_import.py` | Shop-scoped sales imports, duplicate protection, and quarantine file writing |
| `catalog/matching.py` | Safe barcode/ID/name/alias/RapidFuzz matching and per-shop suggestions |
| `preprocessing/units.py` | Unit aliases and conversions; incompatible units stay separate |
| `services/inventory.py` | Atomic stock operations, idempotency, purchase receipts, and stock counts |
| `ingestion/invoice_ocr.py` | PaddleOCR extraction and line validation; does not mutate inventory |
| `services/invoice_import.py` | Pending invoice storage and manually confirmed purchase receipt |
| `ingestion/voice.py` | Whisper/FFmpeg transcription and rule-based English/Hindi command parsing |
| `services/unmet_demand.py` | Explicit unmet-demand event validation and shared-ID deduplication |
| `forecasting/features.py` | Lag/rolling/calendar/category features using past observations only |
| `forecasting/evaluation.py` | Chronological recursive holdout, baseline/model metrics, artifacts, and charts |
| `services/analysis.py` | Per-shop/network forecasts, optimizer fields, forecast snapshots, stock position, and idempotent alerts |
| `services/job_lease.py` | Database-backed lease for a singleton scheduled job across API workers |
| `services/exports.py` | CSV export for the transfer engine |
| `optimization/` | Read-only candidate graph, multi-shop allocation, supplier procurement, and capacitated logistics. See [optimizer contracts and model](OPTIMIZATION.md). |
| `static/dashboard.html` | Small API-backed demo dashboard; the API key is held only in the current page |
| `cli.py` | Manual migrate, seed, analyze, train, alerts, and serve commands |

## Persistence model

The initial migration defines shops, canonical products, shop-specific products,
inventory, an append-only inventory movement ledger, incoming purchases,
historical sales, unmet demand, forecasts, alerts, invoice imports, and local
events. The next migration adds invoice unit cost, CSV-import idempotency
records, job leases, and hashed shop API keys. Follow-up migrations prevent
duplicate invoice numbers per shop and persist forecast freshness and synthetic
provenance with scheduled forecast snapshots.

Important boundaries:

- `canonical_products` is the shared product identity; `shop_products` stores
  each retailer's SKU, inventory unit, lead time, and prices.
- `inventory.current_stock` is physical on-hand stock; reservations are tracked
  separately and cannot exceed on-hand quantity.
- Inventory changes and their ledger movement commit in one transaction.
- Sales are bounded by unreserved stock. Purchase receipts add inventory; an
  invoice never overwrites the stock count.
- Unmet demand records only requests a shopkeeper explicitly reports. The
  system does not manufacture lost-sales observations.
- Synthetic data is labelled separately from merchant-entered data.

## Identity, authorization, and error handling

The API stores only SHA-256 digests of generated shop bearer keys. Each shop
route checks that the bearer key belongs to the `shop_id` in the URL. An
administrator token guards shared-catalog and administration routes. For an
isolated local demo only, `STOCKMESH_ALLOW_DEMO_HEADER=true` permits a
shop-scoped `X-Shop-Id` header instead of a key.

This is an integration hook, not a complete identity provider: the main
StockMesh platform should mint/revoke keys or replace this layer with its
authenticated user/session service. Database failures are not converted into
success-shaped responses. Domain validation maps to 422, missing resources to
404, insufficient stock and idempotency conflicts to 409, and unavailable
optional OCR/voice runtimes to 503.

## Forecasting and monitoring

For each product, the forecasting feature builder uses previous-day, 7/14-day
lags, shifted rolling demand/unmet-demand values, stockout signals, calendar,
shop, and product features. Evaluation uses a chronological holdout and a
recursive forecast; future actual sales are never fed into subsequent forecast
steps. A moving-average baseline is compared with Random Forest and XGBoost.
Model selection uses the chronological validation window; final comparative
metrics are reported on a later, separate test window. The best validation
7-day MAE is selected when that horizon is present.

Safety stock uses the documented fixed-lead-time independent-demand formula.
Low-history forecasts use a flagged fallback. Only confirmed orders due in the
future and inside a fresh forecast's protection period count as incoming;
overdue orders are reported separately. Demand observations older than two
calendar days (or missing/future-dated history) are flagged, and stale forecasts
cannot authorize transfers or forecast-derived stock alerts. Transferable
surplus is capped at physically available unreserved stock and rounded down to
whole units for indivisible products.

APScheduler runs inventory analysis, forecast generation/persistence, and
alert refresh at a configurable interval. A process-level single-instance
setting and database lease prevent overlapping scheduled jobs across API
workers. Manual global refresh uses the same lease; shop-level refreshes use
the same idempotent database upserts. Forecast rows are uniquely keyed by
product/date/horizon/method. Alerts are uniquely keyed by product, type, and
as-of date; refresh also deactivates stale active alerts.

The network endpoint returns flat shop-product recommendation records with
canonical/shop IDs, coordinates, stock components, supplier economics,
forecasts, horizon/lead time, freshness, and provenance. Stale data, missing or
invalid coordinates/units, and invalid prices set `actionable=false` with
explicit reasons. The optimizer consumes these values; it does not receive
authority to apply transfers.

The allocation API compiles the Phase 1 directed graph into donor and
recipient capacities, an integer lot model, and shipment economics.
`allocation_problem.py` applies delivery gates and profit thresholds,
`allocation_solvers.py` provides the three backends, and `allocation.py`
validates each plan and produces balances and diagnostics. All backends use
the same candidate graph and snapshot from the existing database adapter.
The route is administrator-only and does not participate in inventory
transactions or the alert scheduler.

The administrator procurement route runs the existing allocation pipeline
against the current network snapshot. Procurement validates Phase 2 shortage
balances, matches request-scoped supplier catalogues, and runs a CP-SAT
quantity and discount model. An independent pricing pass checks each plan
and its apportioned charges. Counterfactual solves provide fair-basket
comparisons and protect shops against higher pooled pricing. PO creation
and receipt remain in the existing shop-scoped inventory service.

The administrator logistics route runs allocation and procurement on the
same network snapshot. `logistics_shipments.py` projects their proposed
quantities into traceable pickup/delivery pairs. `logistics_matrix.py` owns
directed travel estimates. `logistics_solver.py` and `logistics_routes.py`
provide routing backends and independently validate selected sequences.
`logistics_economics.py` replaces estimated freight with reconciled route
shares, and `logistics.py` owns bounded retries and pooled supplier holds.
OSRM is operator-configured and receives coordinates only. Logistics has no
execution side effects or persistence.

Phase 5 adds an explicit execution boundary. Administrator proposal creation
recomputes the optimizer pipeline and freezes the accepted route and economics.
The lifecycle service serializes commands per transaction and composes the
existing inventory ledger and PO services within its database transaction.
Versioned approvals, custody counters, simulated settlements and audit events
are stored independently of the optimization reports. [Transaction architecture](TRANSACTIONS.md)

### Geospatial read model

Phase 6 adds a read model to the existing alert-refresh transaction. The
map API reads geography, observed stock, persisted analytics and authorized
Phase 5 transaction projections. The spatial adapter selects PostgreSQL
PostGIS geography or the configured Haversine backend. Administrators can
explicitly project Phase 1–4 plans as GeoJSON. The static Leaflet dashboard
uses bounded viewport queries and exposes neighbourhood cells above the
participation threshold. [Spatial schema and map architecture](GEOSPATIAL.md)

### Business intelligence

Phase 7 builds read-only business reports over existing snapshots and ledgers.
Its section modules calculate each metric from the bounded source scope, and
the report service takes a single committed snapshot for each request. The
static analytics dashboard and CSV endpoints consume the same schemas.
[Business intelligence architecture](BUSINESS_ANALYTICS.md)

### Digital twin and final evaluation

Phase 8 adds an experimental-only synthetic world and event journal. Strategies
share prefabricated exogenous demand and supplier events and each receive a new
private SQLite execution database. Strategy D composes the actual Phase 1–5
planning and transaction services, then audits inventory, settlement, map and
analytics results. An admin-only worker API runs bounded jobs outside normal
dashboard requests. Experiment configuration/results are stored in an
independent local artifact directory; there is no operational schema migration
or production database connection for these workers. See
[simulation design](SIMULATION.md).

## Local demo versus deployment

With `DATABASE_URL` unset, the project uses SQLite and keeps demo data in
`data/stockmesh_demo.db`. SQLite adapts `Decimal` parameters to floating point;
PostgreSQL uses `NUMERIC` and is recommended for multi-user operation. The
project uses Psycopg directly, so SQLAlchemy/Alembic are not required.

The Docker Compose setup runs PostgreSQL 16 and the Python 3.12 core API locally.
PostgreSQL uses the persistent `stockmesh-postgres-data` volume; a one-shot
initializer applies migrations and seeds an empty database before the API
starts. The API container runs as a non-root user, reads secrets from the
git-ignored `.env` file, binds to loopback, and mounts the existing model
artifacts. This local stack has been verified, but no hosted database,
Supabase project, public deployment, or production authentication provider is
included. The optional `api-media` Compose profile uses Python 3.11 and
compatible PaddleOCR/PaddlePaddle, Whisper, and FFmpeg dependencies on a
separate loopback port; it shares PostgreSQL and does not start a second
scheduler. The default core image returns 503 for OCR/audio inference; the
optional service was verified with actual local PaddleOCR and Whisper
inference. The synthetic English speech required product review, and the
synthetic Hindi speech was transcribed incorrectly, so neither path bypasses
merchant confirmation. These TTS checks do not establish human-speaker
accuracy; see `DEMO_GUIDE.md` for the observed results.

The Phase 6 development image adds PostGIS to PostgreSQL 16 using the same
volume and mount. Follow the backup and upgrade procedure before changing an
existing database image. [Safe PostGIS upgrade](GEOSPATIAL.md#safe-development-compose-upgrade)
