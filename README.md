# StockMesh Data & Inventory Subsystem

StockMesh is a beginner-friendly data-engineering and inventory-optimization
prototype for local retailers. It includes shop-scoped stock operations, CSV
sales ingestion, product matching, unmet-demand tracking, forecasting and
evaluation, monitoring alerts, and optional invoice/audio input.

The sample data is deterministic and synthetic. Forecasts are decision support:
they are not a guarantee of future demand and should be reviewed by a shopkeeper.

## Requirements and setup

Use Python 3.10 or later. The core project is tested on the Python version
available in this workspace. From PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

The commands below use the virtual-environment interpreter explicitly, so shell
activation is optional.

## Create and explore the demo

Generate the labelled synthetic CSV fixtures and load them into the default
SQLite demo database:

```powershell
.\.venv\Scripts\python.exe scripts\generate_sample_data.py
.\.venv\Scripts\python.exe -m stockmesh.cli migrate
.\.venv\Scripts\python.exe -m stockmesh.cli seed
```

Seed data is inserted once; it is not destructive and does not clear an existing
database. The default fixture has 10 shops, 50 canonical products, 500 shop
products, 180 days of synthetic sales, inventory movements, purchase orders,
and explicitly recorded synthetic unmet demand. Latent demand is provided only
as a separate synthetic evaluation reference.

Generate a separate, recent network demo and add it without replacing the
existing database:

```powershell
.\.venv\Scripts\python.exe scripts\generate_fresh_demo_data.py --seed 20261208
.\.venv\Scripts\python.exe -m stockmesh.cli seed-fresh-demo
```

By default this creates 180 days of synthetic sales ending today, recent unmet
demand, current inventory, and confirmed incoming orders for two nearby shops
sharing three canonical products. Every row is labelled synthetic. The seed is
additive/idempotent and refuses a dataset older than two days; regenerate it
before seeding if needed.

Set an administrator token before starting the API:

```powershell
$env:STOCKMESH_ADMIN_TOKEN = "replace-with-a-long-random-secret"
.\.venv\Scripts\python.exe -m stockmesh.cli serve
```

Open `http://127.0.0.1:8000/docs` for the interactive OpenAPI page. `GET /health`
checks database connectivity. Administrator routes require the
`X-Admin-Token` header. Shop routes require a bearer API key; create one from an
administrator session using `POST /admin/shops/{shop_id}/api-keys`. The raw key
is returned only once. Store it securely and revoke it with the key ID when it
is no longer needed.

The `X-Shop-Id` development shortcut is disabled by default. It can be enabled
for an isolated local demo with `STOCKMESH_ALLOW_DEMO_HEADER=true`; never enable
it for a shared or production deployment.

## Useful commands

```powershell
.\.venv\Scripts\python.exe -m stockmesh.cli analyze 1
.\.venv\Scripts\python.exe -m stockmesh.cli train
.\.venv\Scripts\python.exe -m stockmesh.cli alerts
.\.venv\Scripts\python.exe -m pytest -q
```

## Phase 8 digital twin and strategy evaluation

Phase 8 adds an isolated, synthetic event replay, four paired operating
strategies, three ablations, eleven scenario presets, a one-factor sensitivity
sweep and 10/20/50/100-shop stress runs. It runs in private simulation storage;
it does not access or change operational inventory. Run a small comparison:

```powershell
python -m stockmesh.simulation.cli run .\data\phase8-demo --days 3 --seed 42 --replications 3 --ablations
```

Choose a new output directory for each CLI run. For an interactive run, start the API and
open `/dashboard/simulation` with the administrator token. See
[simulation architecture](SIMULATION.md), [measured results](EVALUATION_REPORT.md),
and [final audit](FINAL_SYSTEM_REPORT.md). These are synthetic experiments,
not observed retailer outcomes.

`train` evaluates on separate chronological validation and test windows,
selects a model using validation 7-day MAE (or the first requested horizon if
7 days is not evaluated), then fits and saves the selected deployable model
under `artifacts/models/`.
Evaluation JSON, comparison charts, per-group metrics, feature importance, and
model metadata are written beside it. Synthetic-data results do not establish
real-world accuracy.

## Configuration and database

Leave `DATABASE_URL` unset to use the local SQLite demo. For PostgreSQL, set a
Psycopg-compatible URL, for example:

```text
postgresql://user:password@localhost:5432/stockmesh
```

Apply the dialect-specific plain SQL migrations with
`python -m stockmesh.db.migrate`. SQLite is intended for local demos; it stores
decimal quantities as floating-point values. PostgreSQL uses `NUMERIC` for
decimal arithmetic and is preferred for multi-user deployments. The schema
source is in `db/migrations/`; the migration runner tracks applied versions.
The Compose setup below runs PostgreSQL locally with persistent Docker-volume
storage and applies migrations before seeding and starting the API.

Set `STOCKMESH_DEMO_MODE=false` for a non-demo deployment. Set
`STOCKMESH_SCHEDULER_ENABLED=false` to disable the in-process scheduled alert
refresh, or tune its interval with `STOCKMESH_ALERT_INTERVAL_MINUTES` (default
15). A database lease prevents overlapping scheduled runs across API workers.
Scheduled/manual refresh persists forecasts with data freshness and synthetic
provenance and upserts alerts without duplicates.

## Docker Compose: PostgreSQL and API

To run the dashboards, API, and OCR/speech endpoints on a single local address,
configure `.env` as described below and start the full configuration:

```powershell
docker compose -f compose.yaml -f compose.full.yaml up --build -d
```

Open `http://localhost:8000`. The inventory dashboard links to the network map,
business analytics, digital twin, and API documentation on the same address.

For the reproducible hackathon demonstration, run:

```powershell
.\.venv\Scripts\python.exe scripts\start_hackathon_demo.py
```

This starts a separate PostgreSQL-backed synthetic demo with a shop login at
`http://localhost:8003/login`. Its API image adds Argon2 to the existing media
image. The dated volumes retain the dataset and forecast artifacts. See the
[demo walkthrough and verification report](FINAL_DEMO_READINESS_REPORT.md).

The demo launcher creates one account per shop and prints the path to the
local credential file. For the December 10 demo, display it in PowerShell with:

```powershell
Get-Content "$env:LOCALAPPDATA\StockMesh\Hackathon\2026-12-10\shop-auth\shop-logins.json" -Raw |
    ConvertFrom-Json | Format-Table username, shop_id, password -AutoSize
```

Shop sessions expire after eight hours. The map and analytics open in the
signed-in shop's scope. Administrator access still uses `X-Admin-Token`, and
programmatic shop access still accepts bearer API keys. The media routes on
the same origin also accept shop sessions with `X-CSRF-Token` from
`GET /auth/session` for write requests. HTTPS requests receive Secure cookies.
For TLS termination in front of the API, set `STOCKMESH_SECURE_COOKIES=true`
and configure the trusted HTTPS origin as `STOCKMESH_PUBLIC_ORIGIN` if needed.

The included Compose configuration starts PostgreSQL and the FastAPI
container, applies migrations, and loads the synthetic fixture before the API
starts. PostgreSQL data is kept in the named `stockmesh-postgres-data` volume;
model artifacts remain in `artifacts/models/`, and invoice quarantine data is
kept in a separate named volume.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Use a long random hex password and a separate long random admin token.
# If PowerShell cannot find Docker, add Docker Desktop's CLI directory:
$env:PATH = "$env:LOCALAPPDATA\Programs\DockerDesktop\resources\bin;$env:PATH"
docker compose config --quiet
docker compose up --build -d
docker compose ps
docker compose logs db-init
```

The `.env` file is git-ignored; do not commit or share it. The API and database
ports are bound to loopback by default: dashboard and API at
`http://127.0.0.1:8000`, OpenAPI at `http://127.0.0.1:8000/docs`, and PostgreSQL
at `127.0.0.1:5432`. The API health check reports `postgresql` when its
database connection is ready.

Seeding is non-destructive: an existing database is not cleared or reseeded.
`docker compose stop` and `docker compose down` preserve the PostgreSQL volume.
Do not use `docker compose down --volumes` unless you intentionally want to
delete the persistent database. Use a managed PostgreSQL instance and a secret
injection mechanism for a real deployment; the local Compose configuration is
for development only.

The standalone Dockerfile targets Python 3.12 and runs as a non-root user.
Compose is the recommended local container launch because it provides the
database, persistence, migration, and seed steps together.

The teammate integration endpoint is
`GET /admin/network/analysis?horizon_days=7` with `X-Admin-Token`. It returns
canonical/shop IDs, coordinates, stock components, surplus/shortage, unit
prices, forecasts, horizon/lead time, freshness, provenance, and explicit
actionability reasons. See [INTEGRATION.md](./INTEGRATION.md) for the complete
contract and sample payload. `POST /admin/alerts/refresh` manually runs
all-shop analysis, forecast generation, and alert refresh. The dashboard also
has a shop-level refresh button.

## Ingestion and optional inputs

Sales CSV upload: `POST /shops/{shop_id}/sales/import` (multipart field `file`).
Required headers are `source_sku`, `sale_date`, and `quantity_sold`; optional
headers are `unit` and `sales_amount`. A row is rejected if its shop SKU is
unknown, its unit cannot be safely converted, or a sale already exists for that
product and date. Rejected rows are saved under `data/quarantine/` and are never
silently discarded.

Run actual OCR and speech processing in the optional CPU media service:

```powershell
docker compose --profile media up -d --build api-media
```

The media API listens on `http://127.0.0.1:8001`, shares the core database and
shop keys, and does not start a second scheduler. Its Python 3.11 image includes
PaddleOCR/PaddlePaddle, Whisper, and FFmpeg; first inference may download model
weights. `scripts/generate_media_samples.py` creates a synthetic invoice image
and local TTS English/Hindi WAV samples. OCR validates units/line totals and
suggests catalogue matches; invoices remain pending until the merchant maps
and confirms them. Duplicate invoice files and non-empty invoice numbers are
rejected per shop.

`POST /shops/{shop_id}/voice/parse` accepts a manual transcript. The audio
endpoint accepts WAV, MP3, M4A, FLAC, OGG, or MP4 files and supports English and
Hindi transcription/translation. These language options do not guarantee
reliable recognition: in local TTS smoke tests, English produced a plausible
quantity but an ambiguous product match, while Hindi was transcribed
incorrectly. Voice parses only suggest an action; the merchant must explicitly
confirm a shop product, quantity, and unit before any inventory operation is
applied. Model downloads and audio decoding may require internet access.
Accuracy with human speakers, dialects, noise, and retail vocabulary is
unmeasured; parsing is rule-based and never treated as calibrated confidence.

## Architecture and limitations

The `src/stockmesh` package separates API schemas/routes, database migrations,
CSV ingestion, catalog matching, unit normalization, inventory services,
analytics, forecasting, and job scheduling. See [ARCHITECTURE.md](./ARCHITECTURE.md)
for the data flow, [INTEGRATION.md](./INTEGRATION.md) for request contracts,
and [DEMO_GUIDE.md](./DEMO_GUIDE.md) for an end-to-end walkthrough.

Historical demand targets use observed sales plus explicitly recorded unmet
demand. Unrecorded missed sales are not invented. Safety stock uses a
service-level z-score, sample standard deviation, and fixed supplier lead time;
insufficient history is flagged with low confidence. Scheduled alerts are
projections, not autonomous purchase orders.

This is a backend subsystem, not a complete retailer product. A production
deployment still needs a retailer-facing UI, managed secrets, production-grade
authentication and authorization, backups, rate limits, operational monitoring,
and hardened deployment configuration. PostgreSQL migrations, persistent
storage, inventory transactions, model-backed forecasts, dashboard, and CSV
export have been exercised locally in Docker. OCR/audio use an optional media
service; synthetic model metrics do not establish real-world forecast
performance.
