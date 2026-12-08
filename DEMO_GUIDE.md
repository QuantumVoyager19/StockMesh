# StockMesh end-to-end demo

## 1. Install and seed synthetic data

From the repository root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe scripts\generate_sample_data.py
.\.venv\Scripts\python.exe -m stockmesh.cli migrate
.\.venv\Scripts\python.exe -m stockmesh.cli seed
```

The generated fixture is deterministic: 10 shops, 50 canonical products, 500
shop products, 180 days of synthetic observed sales, and synthetic inventory,
purchases, events, and unmet demand. It contains no real retailer data. Latent
simulated demand is kept separate from observed sales and recorded unmet
demand.

### Add fresh demonstration recommendations without replacing existing data

The separate fresh fixture has two nearby synthetic shops, three shared
canonical products, 180 daily sales records per shop-product, recent unmet
demand, current inventory, reservations, and confirmed incoming POs:

```powershell
.\.venv\Scripts\python.exe scripts\generate_fresh_demo_data.py --seed 20261208
docker compose exec api python -m stockmesh.cli seed-fresh-demo
docker compose exec api python -m stockmesh.cli train
docker compose exec api python -m stockmesh.cli alerts
```

By default the generated sales end on today's date. To reproduce a fixture,
keep both `--seed` and `--as-of-date` the same. The source CSVs and metadata are
in `data/fresh_demo/`; all rows carry synthetic labels and the two shop names
are explicitly prefixed `[SYNTHETIC DEMO]`. The additive seeder refuses a
fixture more than two days old, does not alter existing shops/products, and
will not seed the same demo shops twice. Retrain after seeding so the model
metadata's input date range and synthetic provenance match the current
demonstration set.

The integration endpoint is
`GET http://127.0.0.1:8000/admin/network/analysis?horizon_days=7` with the
`X-Admin-Token` header. It returns a flat `recommendations` array with the
shared canonical product, donor/recipient shop fields, coordinates, stock,
cost/price, forecast horizon, supplier lead time, freshness, provenance, and
explicit `actionable`/`non_actionable_reasons`. Use the response schema and
sample in `INTEGRATION.md`; the example values are illustrative. Never treat
synthetic demo rows as real inventory transfers.

`seed` only inserts into an empty shop database. It will not clear or overwrite
an existing database. To restart an isolated demo, point `DATABASE_URL` to a
new SQLite file rather than deleting an existing database with user data.

### Use PostgreSQL in Docker instead

Docker Desktop and Docker Compose can run the API with a persistent local
PostgreSQL database. Copy `.env.example` to `.env`, replace the two secret
placeholders, then run:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Edit .env; use a random hex password and a separate random admin token.
$env:PATH = "$env:LOCALAPPDATA\Programs\DockerDesktop\resources\bin;$env:PATH"
docker compose up --build -d
docker compose ps
docker compose logs db-init
```

The one-shot `db-init` service applies migrations and seeds only an empty
database before the API starts. The API is at `http://127.0.0.1:8000`; the
dashboard and `/docs` are available there. PostgreSQL data survives
`docker compose stop` and `docker compose down`; do not add `--volumes` when
stopping if the database should be preserved. The existing trained model files
are mounted from `artifacts/models/`.

The dashboard's **Refresh analysis and alerts** button refreshes the current
shop. For a manual all-shop refresh, use `docker compose exec api python -m
stockmesh.cli alerts` or `POST /admin/alerts/refresh` with the admin token.
This runs the same inventory analysis/forecast generation and alert upserts as
the schedule. The job is protected by a database lease; forecast snapshots and
alerts are upserted, so repeated refreshes do not create duplicates.

## 2. Train and review the evaluation

```powershell
.\.venv\Scripts\python.exe -m stockmesh.cli train
```

The command compares a moving-average baseline, Random Forest, and XGBoost on
separate chronological validation and test windows with recursive forecasts.
It selects by validation 7-day MAE when available and saves model metadata,
metrics, charts, per-group metrics, and feature importance (where supported)
under `artifacts/models/`. The report identifies synthetic data; synthetic
accuracy must not be presented as real-world performance.

## 3. Start the API and create a shop key

Set a long random administrator token in the current PowerShell session:

```powershell
$env:STOCKMESH_ADMIN_TOKEN = "use-a-long-random-secret-for-this-demo"
.\.venv\Scripts\python.exe -m stockmesh.cli serve
```

For the Docker Compose deployment, the administrator token is in the local
`.env` file. Read it into the current shell without placing the value in a
command argument:

```powershell
$adminToken = (Get-Content .env | Where-Object { $_ -like "STOCKMESH_ADMIN_TOKEN=*" } |
  Select-Object -First 1) -replace "^STOCKMESH_ADMIN_TOKEN=", ""
```

In another PowerShell window:

```powershell
$admin = @{ "X-Admin-Token" = $adminToken }
$keyResponse = Invoke-RestMethod `
  -Method Post `
  -Uri "http://127.0.0.1:8000/admin/shops/1/api-keys" `
  -Headers $admin
$shopKey = $keyResponse.api_key
$shopHeaders = @{ Authorization = "Bearer $shopKey" }
```

The key is returned once and stored only in `$shopKey` for this session. Keep
the API process and this shell local; do not commit secrets. Open
`http://127.0.0.1:8000/dashboard`, enter shop ID `1` and the key, then load the
dashboard. `/docs` exposes the OpenAPI interface. `/health` confirms that the
database is reachable.

## 4. Explore inputs and outputs

Shop inventory and analysis:

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/shops/1/stock-recommendations?horizon_days=7" `
  -Headers $shopHeaders
```

Record a point-of-sale event (use a unique idempotency key):

```powershell
$products = Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/shops/1/products" `
  -Headers $shopHeaders
$shopProductId = $products.products[0].shop_product_id
$sale = @{
  operation = "sale"
  quantity = "1"
  idempotency_key = "demo-sale-001"
  note = "manual demo sale"
} | ConvertTo-Json
Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:8000/shops/1/inventory/$shopProductId/operations" `
  -Headers $shopHeaders -ContentType "application/json" -Body $sale
```

The product ID is read from `/shops/1/products`; the code does not assume a
particular seeded ID.

Parse a manual voice transcript without applying it:

```powershell
$voice = @{ transcript = "Mere paas Amul milk ke bees packet bache hain." } |
  ConvertTo-Json
Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:8000/shops/1/voice/parse" `
  -Headers $shopHeaders -ContentType "application/json" -Body $voice
```

The response includes the parsed quantity/action and a possible catalogue
match. No stock changes until the merchant submits a separate, explicitly
confirmed request to `/voice/confirm`.

For the transfer engine, download JSON or CSV:

```powershell
Invoke-WebRequest `
  -Uri "http://127.0.0.1:8000/shops/1/exports/analysis?format=csv" `
  -Headers $shopHeaders -OutFile ".\shop-1-analysis.csv"
```

The export distinguishes stock position, incoming quantities, predicted demand,
safety stock, shortage, physically transferable surplus, uncertainty, data
quality, and the as-of date.

## 5. Optional OCR/audio service

The default core API remains lightweight. Build and start the optional
Python 3.11 media service (PaddleOCR/PaddlePaddle, Whisper, FFmpeg) on port
8001:

```powershell
docker compose --profile media up -d --build api-media
docker compose ps
```

Create a synthetic invoice image locally, then generate the English/Hindi
spoken WAV samples in the media container. The audio files are local TTS
samples, not human merchant recordings:

```powershell
.\.venv\Scripts\python.exe scripts\generate_media_samples.py --image-only
docker compose exec api-media python scripts/generate_media_samples.py `
  --output-dir data/media_samples
```

Use the shop key already saved locally, without printing it:

```powershell
$shopKey = (Get-Content "$env:LOCALAPPDATA\StockMesh\shop-1-api-key.txt" -Raw).Trim()
curl.exe -sS -H "Authorization: Bearer $shopKey" `
  -F "file=@data\media_samples\demo_invoice.png" `
  http://127.0.0.1:8001/shops/1/invoices/scan
curl.exe -sS -H "Authorization: Bearer $shopKey" `
  -F "file=@data\media_samples\english_inventory.wav" `
  "http://127.0.0.1:8001/shops/1/voice/transcribe?language=en"
curl.exe -sS -H "Authorization: Bearer $shopKey" `
  -F "file=@data\media_samples\hindi_inventory.wav" `
  "http://127.0.0.1:8001/shops/1/voice/transcribe?language=hi"
```

OCR results contain product suggestions and line validation, but remain
`pending_review`. Manually verify the product mapping, quantity, unit, and
price before calling `POST /shops/{shop_id}/invoices/{invoice_import_id}/confirm`.
The exact audio command must also be reviewed and then explicitly submitted to
`POST /shops/{shop_id}/voice/confirm` with `confirmed: true` and a unique
idempotency key. Re-uploading the same invoice or invoice number for one shop
returns a duplicate conflict. OCR quality can vary with print quality, image
rotation, handwriting, and language. Whisper accuracy varies by accent,
dialect, noise, and model size; model weights may download on first use.
Nothing in the scan/transcribe endpoints changes stock.

### Verified results and limitations

The local media service at `http://127.0.0.1:8001` was exercised with actual
PaddleOCR and Whisper inference. The synthetic invoice returned two validated
lines: 2 Amul Taaza Milk 500 ml packs at 32.00 each, and 3 Mother Dairy Toned
Milk 500 ml packs at 31.00 each. Both stayed pending merchant review. Scanning
the same invoice again returned HTTP 409; Shop 1 stock remained Amul 21 and
Mother Dairy 5.

The English TTS sample transcribed to “I have 20 packs of a mule, Tarza Milk.”
It parsed a quantity of 20 and a `set_current_stock` intent, but left product
selection for manual review. The Hindi TTS sample was transcribed incorrectly
and required clarification. These samples are generated by local TTS, not
human speakers, and do not establish recognition accuracy for real merchants.
An unconfirmed voice operation returned HTTP 409 and did not update inventory.
Use Whisper's default `base` model; a truncated `small` model download failed
its checksum and was not enabled.

The PostgreSQL-backed core and optional media health checks both returned
`ok`. In the final live smoke test, the dashboard and authenticated Shop 1
analysis, forecast, stock-recommendation, unmet-demand, and CSV export routes
all returned HTTP 200. The complete Linux-container test suite passed 61 tests.

## 6. Reset and cleanup

No reset command deletes databases. Stop the API with Ctrl+C. For a fresh demo,
set `DATABASE_URL` to a new, empty local SQLite path and repeat migration and
seed. Do not reuse the sample data as merchant data.
