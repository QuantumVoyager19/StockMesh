# Development log

## Current implementation

This work continues from the approved starter rather than replacing it. The
original CSV validation and deterministic sample data are preserved and
extended.

### Foundation and data model

- Verified the available Python/Git environment and retained the local virtual
  environment.
- Kept a small DB-API layer instead of SQLAlchemy/Alembic because their native
  extension/launcher was blocked by Windows Application Control in this
  environment.
- Added versioned plain SQL migrations for SQLite and PostgreSQL, including a
  follow-up migration for invoice unit cost, import tracking, worker leases,
  and hashed shop API keys.
- Expanded deterministic synthetic fixtures to 10 shops, 50 canonical
  products, 500 shop products, 180 days of sales, and separate latent demand.
- Verified full SQLite seeding in a temporary database: 90,000 sales, 1,046
  unmet-demand events, 91,696 movements, 9,494 purchases, and 60 local events.

### Data and inventory

- Added CSV row validation, date/number/unit normalization, duplicate handling,
  per-row quarantine reporting, shop-scoped sales imports, and upload
  idempotency.
- Added canonical matching by barcode/ID, normalized name, confirmed alias,
  then RapidFuzz; ambiguous matches remain for human review.
- Added shop and catalogue setup hooks, API-key management, atomic purchase,
  sale, reservation, adjustment, waste, stock-count, and receipt operations.
- Added explicit unmet-demand recording and shop/neighbourhood aggregation.
- Fixed demand-target construction so an explicitly recorded unmet-demand
  event is retained even when the shop did not submit a sales row for that day.

### Forecasting and analysis

- Added leakage-aware lag/rolling/event features, recursive forecasts, a
  moving-average baseline, Random Forest, and XGBoost.
- Added separate chronological validation and later test windows; models are
  selected by validation MAE and evaluated with MAE, RMSE, WAPE, bias, and
  demand-spike error. Persisted metadata includes both cutoffs and metrics.
- Added safety-stock, inventory-position, shortage/surplus, transferable-stock,
  data-quality, and stale-alert handling.
- Added CSV/JSON integration outputs and shop/network analysis.

### API, operations, and optional inputs

- Added FastAPI routes with shop-scoped hashed bearer keys, an administrator
  token hook, Pydantic schemas, consistent domain error responses, and OpenAPI.
- Added local dashboard, CLI commands, and a database-lease-protected
  APScheduler alert refresh.
- Added a real optional PaddleOCR code path with a pending-review/confirm
  workflow and a manual invoice-entry fallback.
- Added a real optional Whisper code path with English/Hindi rule-based
  transcript parsing and a separate explicit confirmation endpoint.
- Added Docker Compose for a PostgreSQL 16 service, persistent named volumes,
  a migration/seed initializer, and a loopback-only FastAPI container. The
  existing trained model directory is mounted into the backend.
- Fixed PostgreSQL-specific DB-API batch inserts, synchronized identity
  sequences after explicit fixture IDs, used native boolean values/literals in
  cross-dialect SQL, and converted nullable unmet-demand analytics to JSON-safe
  nulls.

## Environment limitations

- Docker Desktop 4.102.0, Docker Engine 29.10.1, and Compose 5.8.1 are
  available. Docker CLI is installed under the per-user Docker Desktop folder,
  which is not on this shell's PATH; Compose commands were run using that
  installed CLI.
- The default core image intentionally omits PaddleOCR/PaddlePaddle, Whisper,
  and FFmpeg; its OCR/audio routes return explicit 503 responses. The optional
  media profile provides the actual CPU inference runtime on port 8001 and is
  verified below. Manual transcript parsing and invoice entry remain available
  through the core API.
- No Supabase credentials or public deployment are available. This verifies a
  local PostgreSQL-in-Docker deployment only.
- The latest Windows-host pytest attempt was blocked while loading Pandas'
  native DLL by Windows Application Control. The complete suite was run in a
  disposable Linux container instead.
- Sentence Transformers were not added: the small SKU catalogue, safe
  RapidFuzz matching, and manual-review path do not justify another heavy model
  dependency for this demo.

## Verification record

- Docker Compose configuration validated, the backend image built, and the
  PostgreSQL/API services are running. PostgreSQL readiness and FastAPI health
  both report success.
- PostgreSQL migrations **001–003** were applied. The persistent database was
  seeded with 10 shops, 50 canonical products, 80 aliases, 500 shop products,
  90,000 sales, 1,046 unmet-demand events, 91,696 initial inventory movements,
  9,494 purchases, and 60 calendar events. Later smoke-test stock adjustments
  were reversed; the inventory quantity was restored.
- Verified PostgreSQL reads and transactional/idempotent inventory writes;
  verified analysis, 50 XGBoost forecasts, stock recommendations,
  unmet-demand analysis, model evaluation, alert listing/refresh, dashboard,
  and CSV export over the running backend. Temporary shop API keys were
  revoked.
- Baseline full suite: **44 passed** in 15.06 seconds in the Docker-based
  Python 3.12 test run.
- Full training/evaluation completed. XGBoost was selected by 7-day validation
  MAE (0.7839); its later test-window 7-day MAE was 0.7993. Cutoffs, metrics,
  and generated artifacts are recorded in `MODEL_REPORT.md`.
- The package installed in editable mode, and `python -m stockmesh.cli --help`
  verified the CLI. The generated `stockmesh.exe` launcher is blocked by
  Windows Application Control in this environment, so documented commands use
  the Python module entry point.
- Confirmed setuptools is configured to include `static/*.html` as package
  data. Compose binds API and PostgreSQL ports to `127.0.0.1`; PostgreSQL data
  and quarantine files are in named Docker volumes, while model artifacts stay
  in the existing host directory.
- The initial OCR/audio 503 responses were from the intentionally lightweight
  core image. Actual OCR and Whisper inference were subsequently verified in
  the optional media profile; see the final media verification below.
- `MODEL_REPORT.md` contains actual synthetic validation and test results; it
  explicitly warns that these do not establish real-world forecasting accuracy.
- After the inventory audit, the complete suite passed **52 tests** in the
  Linux Docker environment. The dev extra includes `httpx2` for the currently
  resolved Starlette `TestClient` implementation.

## Inventory mathematics audit

- Shop 1's milk products each have 180 daily sales and 180 unmet-demand records
  through 2026-06-29. Both sources are labelled synthetic. The forecast inputs
  were 162 days old on 2026-12-08, despite the model itself having been trained
  on 2026-12-07.
- The displayed forecasts and safety stock reproduce from the database.
  Safety stock is the 95% normal quantile times the sample standard deviation
  of daily sales plus same-day unmet demand, times the square root of supplier
  lead time.
- For Amul, on-hand/reserved/available stock is 21/0/21 packs; the 47-pack
  confirmed order was due 2026-07-03 and there are no backorders. Its 7-day
  forecast is 42.4588, daily-demand sample standard deviation is 1.4900, and
  4-day safety stock is 4.9016. The target is 47.3605 packs.
- For Mother Dairy, on-hand/reserved/available stock is 5/0/5 packs; the
  52-pack confirmed order was due 2026-06-30 and there are no backorders. Its
  7-day forecast is 23.3113, daily-demand sample standard deviation is 1.1656,
  and 7-day safety stock is 5.0726. The target is 28.3839 packs.
- Confirmed purchase orders due in June/July were still counted as incoming in
  December. Overdue orders are now excluded, shown separately, and stale
  forecasts block transfer recommendations and suppress forecast-derived
  low-stock/surplus alerts until demand data is refreshed.
- With those overdue orders excluded, current inventory position is 21 and 5
  packs respectively, producing historical-target shortages of 26.3605 and
  23.3839 packs. These are flagged stale and not presented as actionable
  replenishment forecasts; both transfer quantities are blocked at zero.
- The original calculation correctly produced positions of 68 and 57 and
  projected surpluses of 20.6395 and 28.6161 when it treated those orders as
  incoming. If the inputs were current, transfer quantities would be capped
  and rounded to 20 Amul packs and 5 Mother Dairy packs. The actual forecasts
  are stale, so those hypothetical transfers are not recommended.
- Transfer quantities are now whole units for pieces, packs, bottles, and
  dozens; measurable mass/volume units can remain fractional. The cap still
  respects available (on-hand less reserved) stock and projected requirements.
- The dashboard and CSV expose inventory components, forecast horizon and
  freshness, data provenance, overdue purchase quantities, and transferable
  surplus. Regression coverage includes stale inputs, purchase-window bounds,
  whole-unit transfers, provenance, and alert refresh behavior.
- Rebuilt and restarted only the API container; PostgreSQL remained healthy on
  its persistent volume. The Shop 1 refresh produced 50 active `stale_forecast`
  alerts, and no active forecast-derived stock alerts remained for that shop.

## Fresh demo and integration verification (2026-12-08)

- Generated `data/fresh_demo/` with 180 days of synthetic sales
  (2026-06-12–2026-12-08), two nearby shops, three shared canonical products,
  six shop-products, 1,080 sales rows, four unmet-demand events, and three
  confirmed POs expected within the protection period. The seeder added the
  two shops (IDs 11 and 12) without replacing existing database rows.
- A rebuild initially found the invoice-number unique index already present
  but missing from the migration ledger. Verified the existing index definition
  and made migration 004 idempotent. Migrations 001–005 then completed; forecast
  freshness and synthetic-provenance columns are present. The PostgreSQL
  volume was retained.
- Backed up all seven prior model artifacts before retraining. The new
  XGBoost model was selected by 7-day validation MAE 0.5201. Its later
  7-day test MAE is 0.6610 (42 predictions); training metadata records
  91,080 sales rows and 1,050 unmet-demand rows, dated 2026-01-01–2026-12-08,
  with fully synthetic provenance. These metrics are not real-world accuracy.
- The complete Linux-container suite passed: **60 passed in 21.19 seconds**.
  Windows-host test execution remains blocked by Application Control on
  Pandas' native DLL.
- PostgreSQL analysis processed all 12 shops. The first alert refresh inserted
  456 alerts; a repeated global refresh inserted 0; a repeated Shop 1 manual
  refresh inserted 0. Each fresh demo shop has three persisted fresh forecasts
  with synthetic provenance. SQL checks found zero duplicate forecast keys
  and zero duplicate alert keys.
- Live network output contained 506 shop-product recommendations. For Amul
  milk, donor shop 11 has 112 on hand, 6 reserved, 106 available, 58.7267
  predicted demand, 3.8045 safety stock, 62.5312 target, and 43 whole packs
  transferable. Recipient shop 12 has 2 on hand plus 11 confirmed incoming
  within seven days, 52.9939 predicted demand, 3.8467 safety stock, position
  13, and shortage 43.8406. Both are fresh and synthetic; no transfer was
  executed.
- The Shop 1 dashboard returned HTTP 200; authenticated analysis, forecast,
  stock-recommendation, unmet-demand, model-evaluation, and CSV endpoints
  succeeded. Its 50 older shop-product forecasts remain stale and
  non-actionable, as required by the freshness safeguard. CSV export returned
  HTTP 200 and includes actionability.
- The optional media-service image build and actual OCR/audio inference remain
  in progress at this point in the historical verification record; final
  results are recorded below.

## Final media and end-to-end verification

- The optional CPU media service is running and healthy at
  `http://127.0.0.1:8001`; the PostgreSQL-backed core API remains healthy at
  `http://127.0.0.1:8000`. Both use the same local database and shop API keys.
  The media image includes PaddleOCR 2.10.0, PaddlePaddle 2.6.2, Whisper
  20250625, FFmpeg, CPU-only PyTorch 2.5.1, and CPU-only XGBoost 3.2.0. The
  shared saved XGBoost model also loads successfully in that media runtime;
  the core runtime uses XGBoost CPU 3.4.1.
- Actual PaddleOCR inference on `data/media_samples/demo_invoice.png` returned
  invoice `DEMO-20261208` and two validated lines: Amul Taaza Milk 500 ml,
  2 packs at 32.00 (64.00 total); Mother Dairy Toned Milk 500 ml, 3 packs at
  31.00 (93.00 total). Catalogue matches are suggestions, and the invoice
  stayed `pending_review`.
- Rescanning the invoice returned HTTP 409. Shop 1 stock remained unchanged
  (Amul 21, Mother Dairy 5). A voice confirmation submitted with
  `confirmed: false` also returned HTTP 409 and left stock unchanged.
- Actual Whisper inference used the default `base` model on local TTS WAV
  samples, not human merchant recordings. The English sample transcribed as
  “I have 20 packs of a mule, Tarza Milk.” It parsed quantity 20 and a
  `set_current_stock` action, but product matching remained `manual_review`
  (confidence 0.855; candidates 1004 and 1005). No automatic product selection
  or inventory update occurred. The Hindi sample was transcribed incorrectly
  and returned `needs_clarification`. A final post-rebuild run with regenerated
  samples again produced garbled Hindi text with no usable quantity or product.
  English is not reliable enough to skip confirmation; Hindi recognition is
  not demonstrated as reliable. Accuracy with real speakers, dialects, noise,
  and retail vocabulary is unmeasured.
- An attempted Whisper `small` model download was truncated and failed its
  checksum. Checksum validation was not bypassed; the incomplete cache file
  created by that attempt was removed. The working default remains `base`.
- The scheduler/manual refresh path was verified earlier: the first global
  refresh inserted 456 alerts and an immediate repeat inserted zero. Shop 1's
  50 old forecasts remain stale and non-actionable. The fresh demo has fresh
  synthetic forecasts and a genuine donor/shortage pair, but no transfer is
  executed automatically. The integration contract and representative JSON
  are in `INTEGRATION.md`.
- Final live smoke checks returned HTTP 200 for both health endpoints, the
  dashboard, authenticated Shop 1 analysis, forecasts, stock recommendations,
  unmet-demand analysis, and CSV export.
- The complete Linux-container pytest suite passed: **61 passed in 22.43
  seconds**. Windows-host test execution remains blocked by Application
  Control preventing Pandas' native DLL from loading.
- Start the core stack with `docker compose up -d --build`; start the optional
  media service with `docker compose --profile media up -d --build api-media`.
  The dashboard is at `http://127.0.0.1:8000/dashboard`, API docs at
  `http://127.0.0.1:8000/docs`, and media API docs at
  `http://127.0.0.1:8001/docs`. Keep the persistent PostgreSQL volume; do not
  use `docker compose down --volumes` if its data must be retained.

## Phase 8 digital twin and final evaluation

Added a deterministic, event-driven synthetic world; four operating policies;
three D ablations; actual Phase 1–5 production-service replay for D; isolated
Phase 5 SQLite ledgers; Phase 6 map and Phase 7 settlement cross-checks;
paired statistical reports; scenario/sensitivity/scale studies; and the static
admin simulation dashboard. Dashboard work runs in a bounded child worker with
private DB settings, cooperative cancellation and a cross-process lock.

The complete Windows workspace regression result and native database checks
are recorded in `FINAL_SYSTEM_REPORT.md`. The measured benchmark is in
`EVALUATION_REPORT.md`; tested D did not outperform the traditional independent
baseline in the five-seed short scenario. That result is retained. Phases 1–7
and Kunal's forecasting functions are reused, not rewritten. Phase 8 required
no production database migrations; operational records remain untouched.
