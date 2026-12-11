# StockMesh demo readiness

The demo shop frontend now uses [username-and-password sign-in](http://localhost:8003/login).
The original audit results below describe the verified demo scenarios.

## Baseline diagnostic

The checkout was served by the existing Docker images. The home page, network map, analytics, and digital twin returned HTTP 200. The primary database answered read-only PostgreSQL queries. The following observations were recorded before any demo data or application changes.

| Observed behavior | Evidence | Classification |
|---|---|---|
| Blank map background | `/geo/config` returned no tile URL. The business layer returned 12 features, and the heat endpoint returned six. | Missing optional provider configuration |
| Empty transaction map and history | The authenticated map returned zero transaction features. The execution endpoint returned an empty list, and the transaction table held zero rows. | Missing transaction fixtures |
| Zero settlement and transfer analytics | The finance endpoint returned zero posted obligations, payments, and transfer value. Retail sales were 3,964,300 paise. | Legitimate zero for an empty transaction ledger |
| Unavailable realized margins | The analytics source requires attributable acquisition cost and receipt-to-retail-sale linkage. | Missing source evidence |
| Old demand on the original shops | Shops 1–10 last sold on June 29, 2026. Shops 11–12 last sold on December 8, 2026. Forecast actionability depends on the age of those histories. | Stale data |
| Missing forecast overlays at alternate map horizons | Product `1001` had no stored 1-, 14- or 30-day map snapshots in the original API. The scheduled refresh stores the effective seven-day protection forecast. | Missing stored forecast data |
| Missing commercial planning details | Procurement and logistics schemas accept quotes, budgets, vehicle capacity, stop terms and matrix provenance as request inputs. The operational schema has no supplier, quote, or fleet master tables. | Missing scenario inputs |
| Empty digital twin on first load | The page starts in an idle state. An authenticated experiment creates an isolated simulation ledger. Operational records are intentionally excluded. | Expected idle state |

## Original PostgreSQL snapshot

The database held 12 shops with coordinates, 50 canonical products, 506 shop-product combinations, 91,080 sales rows dated January 1 to December 8, 2026, 506 inventory records, 85 reserved units, 0 backordered units, 1,050 unmet-demand events, 233 confirmed incoming orders, 9,264 received orders, and zero execution transactions. All 91,080 sales rows were marked synthetic. The network API recomputed XGBoost forecasts for all 506 products, but 500 were stale. Of the six actionable rows, three had transferable surplus and three had shortages. Supplying explicit quotes for canonical products `1001`, `1004` and `1021` produced three profitable candidate edges between shops 11 and 12.

### Integration correction

The original OpenAPI schema described `Authorization` as a literal header parameter. Swagger ignores that parameter name for authentication. The API now advertises `ShopKey` as an HTTP bearer scheme across inventory, map, business analytics, and execution. The existing shop-key hash and shop-scoping checks still decide access. The admin routes still require `X-Admin-Token`.

## Improved PostgreSQL dataset

The independent hackathon database was generated for December 10, 2026, with retaining volumes keyed by the reference date. The environment uses the existing XGBoost artifact and the existing application migrations. Reproducible CSV inputs and planner responses are copied to `build/hackathon/2026-12-10/`. They contain no credentials.

| Evidence | Original database | Isolated demo |
|---|---:|---:|
| Shops with coordinates | 12 | 24 |
| Canonical products | 50 | 50 |
| Shop-product combinations and inventory records | 506 | 187 |
| Sales rows | 91,080 | 33,660 |
| Sales dates | 2026-01-01 through 2026-12-08 | 2026-06-14 through 2026-12-10 |
| Combinations with 180 sales days | 506 | 187 |
| Synthetic sales rows | 91,080 | 33,660 |
| Reserved units | 85 | 37 |
| Backordered units | 0 | 0 |
| Unmet-demand events | 1,050 | 344 |
| Confirmed incoming orders | 233 | 59 |
| Received orders | 9,264 | 3,354 |
| Cancelled purchase orders | 0 | 4 |
| Completed execution transactions | 0 | 1 |
| Cancelled execution transactions | 0 | 1 |
| Inventory movement rows | 91,711 | 33,186 |
| Persisted forecast rows | 506 | 561 across 3 horizons |
| Fresh seven-day forecast/map coverage | 6 of 506 | 187 of 187 |
| Fresh 14- and 30-day forecast/map coverage | Not populated for the sampled milk product | 187 of 187 at each horizon |

Four retail clusters around Pune, Mumbai, Nashik and Nagpur use varied shop sizes and assortments. The 22 background shops have 181 combinations generated from daily demand, opening stock, receipts, sales, reservations and adjustments. The two foreground fixture shops add six combinations for the reproducible demonstration with separately seeded historical sales and closing inventory. The foreground pair's historical sales are observations; its stock ledger starts from its explicit closing-stock snapshot. All database inventory snapshots reconcile to the quantity and reservation movements recorded for their respective products. I found zero duplicate daily sales, orphan inventory, or negative/over-reserved records in the isolated demo. Costs and selling prices vary across products; the fixture holds each retail product's catalogue pricing constant across shops.

Both databases had six missing optional barcodes. No audited sale was missing its amount or product reference, no unmet-demand event lacked a product ID, and no shop-product reference lacked its shop or canonical product. All mapped shop coordinates were present. The base CSV had 90,000 daily sales and the original two-shop CSV added 1,080; the database matched that sum.

The scenario payloads provide five competing synthetic suppliers, plus a separate wholesaler for the transfer-and-delivery demonstration, with six quotes in total, lead times, coverage, minimum order quantities, tier prices, capacity and fees. The routing payload provides two vehicles, chilled cargo dimensions, pickup/delivery windows, a depot and a Haversine matrix. Each figure below comes from an executed planner or the transaction ledger. No financial outputs were seeded directly.

The launcher now persists 7-, 14- and 30-day coverage through the existing refresh logic and finishes by restoring the seven-day alert view. The map uses the effective forecast horizon, which covers at least the product's lead time. The demo products have lead times above one day, so a one-day protection overlay is legitimately empty.

## Verified scenarios

| Scenario | Observed result |
|---|---|
| A — Profitable redistribution | One eligible quoted pair for product `1001` at 1.767 km. CP-SAT returned `OPTIMAL` for **40 whole packs** from shop 23 to shop 24. At ₹29 per pack, the transfer totaled ₹1,160. The ₹0.25 per pack-km tariff rounded to ₹0.44 per pack and totaled ₹17.60. Seller profit was ₹1,160 − ₹1,080 = **₹80**. Recipient profit was ₹1,267.20 expected retail proceeds − ₹1,160 − ₹17.60 transport − ₹11.60 platform fee = **₹78**. Combined projected benefit was **₹158**. |
| B — Contested stock | For product `1002`, CP-SAT returned `OPTIMAL` across four eligible donor-recipient edges. It allocated **48 packs from 1 to 9** and **23 from 5 to 13**. Each donor's total stayed within its physically transferable inventory. |
| C — Unprofitable transfer | Raising the per-unit/km charge to ₹100 left the same pair in the input but gave zero allocations. Its rejection reason was `profit_requirements_unattainable`. |
| D — Collective procurement | Shops 9 and 13 pooled **62 + 34 packs** of product `1003`, meeting the winning quote's 63-pack MOQ and tier threshold. **₹3,707.80** landed = ₹3,696 merchandise + ₹4.80 variable delivery + ₹6.50 shared delivery + ₹0.50 fee. The API's standalone basket baseline was ₹4,249.80, for **₹542.00** projected savings. A separate capacity-sharing `individual` solve cost ₹4,350.30 for the same quantities. It applies supplier capacity across both individual orders, which is a different counterfactual. With unviable quote prices, the API produced zero purchase orders. |
| E — Consolidated logistics | OR-Tools consolidated the same two shipments into **one 4.023 km route** at **₹3.52**. The independent benchmark used two routes totaling **7.789 km** at **₹6.03**, yielding **₹2.51** projected transport savings. Both plans scheduled both shipments; each pickup preceded its delivery. Peak consolidated load was **25.3 kg / 29.9 L** under **40 kg / 40 L** limits. These are Haversine estimates. |
| F — Approval, delivery and settlement | Both shops approved. The workflow reserved 40 packs and dispatched 46 across transfer and supplier shipments. At completion the donor went **112 → 72**, the buyer went **2 → 48**, and the network inventory gained exactly **6** external procurement packs. Obligations and simulated payments both totaled **₹1,325.27**, with **₹0** outstanding. A replay of the same completion was idempotent, and a second completion with a new key was rejected. A second demonstration transaction was cancelled before dispatch. Labeled physical-count adjustments start the next demo cycle so the planning scenario can be shown again. |
| G — Supplier disruption digital twin | The browser ran 4 shops, 1 product, 5 days, 2 paired replications, seed 42. Mean fulfilment was **82.08%** for A, **82.08%** for B, **100%** for C and **92.58%** for D. Mean unfulfilled packs were 27.5, 27.5, 0 and 11.5 respectively. The selected live shop's stock and reservations were unchanged afterward. The simulation uses a moving-average forecast on private synthetic observations; operational demo forecasts used XGBoost. Two replications are for presentation only. |
| H — Safeguards | The original allocation endpoint rejected all 500 stale rows and returned one profitable 43-pack allocation on its fresh pair. The unprofitable case returned zero. Browser and API calls rejected bad or cross-shop keys with `401`, invalid coordinates with `422`, and an oversale with `409` while stock stayed at four units. The lifecycle repeat and ledger reconciliation also passed. |

## Feature status and browser verification

| Feature | Status | Evidence |
|---|---|---|
| Inventory dashboard, authentication and sales | PASS | Edge rendered three shop 23 rows from the authenticated `/shops/23/analysis` flow. An invalid key displayed the API's authorization error. PostgreSQL-backed sales, alerts, unmet demand, stock recommendations and CSV export returned HTTP 200 on the original instance. |
| Shop setup, product registration and CSV quarantine | PASS | A disposable HTTP instance created a fictional geocoded shop, normalized a canonical unit and registered the shop product. The CSV imported one known-SKU sale, quarantined one unknown SKU and returned `409` on an identical re-upload. Inventory stayed unchanged by historical-sales import. |
| XGBoost and safety-stock inputs | PASS | The original network returned 506 XGBoost outputs. The demo generated 187 current seven-day persisted snapshots. The live forecast response reported `xgboost` for all three browser-tested products. The seller stock and buyer shortage drove the observed optimizer decision. |
| Network map and both heat layers | PASS | Edge showed 40 visible features after the cancellation fixture and 10 preview features with `FEASIBLE` routing. The browser requested both heat layers. Predicted and unmet heat endpoints returned 187 and 50 features. Nearby search returned eight shops at a five-kilometre radius. |
| Transfer, B2B pricing, collective procurement and route optimization | PASS | Executed HTTP cases A–E against the date-specific PostgreSQL records. Planning is available in the map preview and API documentation. |
| Transaction execution and financial analytics | PASS | Existing lifecycle services created the completed and cancelled examples. Edge displayed the same ₹1,325.27 as the finance API, and the settlements CSV endpoint exported the records. All analytics tabs loaded, including 30 recommendation cards matching the API. The map endpoint returned 16 transaction features. |
| Digital twin | PASS | Completed the browser-submitted scenario G and rendered four strategy rows without changing the checked operational inventory. |
| Swagger shop authentication | PASS | Swagger's **Try it out** executed an authenticated GET for shop 23 after bearer authorization. The same key returned `401` for shop 24. |
| OCR and speech | PARTIAL | PaddleOCR extracted two lines from the sample invoice. The real English Whisper endpoint returned a transcript and required merchant confirmation. Hindi accuracy remains limited; this audit did not retest it. |
| Tile providers, road routing and PostGIS | PARTIAL | Tile-free Leaflet maps and PostgreSQL Haversine calculations ran. An authorized tile provider, OSRM road distances, and a PostGIS-enabled deployment were outside the verified demo configuration. |
| Standalone procurement, routing and transaction management screens | NOT IMPLEMENTED | These operations are available through Swagger/API. The existing map preview and analytics display their outputs. |
| Bulk inventory CSV upload | NOT IMPLEMENTED | The CSV endpoint imports historical sales. Stock is managed through counts, movements, purchase receipts and confirmed invoice lines. |
| Realized buyer/seller margin and emissions | PARTIAL | Projected margins and posted settlements are available. Realized margin requires attributable lot and sale costs. Emissions require an explicit comparable baseline and sourced conversion factor. |

The Edge run captured no unhandled JavaScript exceptions or unexpected local HTTP failures. The Linux test suite with separate PostgreSQL test databases returned **218 passed, 4 skipped**, with three OR-Tools SWIG deprecation warnings. The skipped tests were three browser harness tests that require Chrome configured inside the test environment, and one PostGIS-dependent assertion after its Haversine fallback verified. The separate live Edge run exercised the deployed dashboard pages.

## Start and present the demo

Keep Docker Desktop running. From the repository root:

```powershell
.\.venv\Scripts\python.exe scripts\start_hackathon_demo.py
```

The command uses the already-built `stockmesh-media:local` image and copies the existing trained artifacts into a separate writable demo volume. It starts the isolated app at [http://localhost:8003](http://localhost:8003) and retains PostgreSQL and generated artifacts in independent dated volumes. Running it again on the same date reuses the database and credentials. I restarted both demo containers and verified the stored transaction, forecasts, shop keys and browser workflow. On a new date, the launcher prepares fresh data in new demonstration volumes and retains previous volumes. The existing unified app at [http://localhost:8000](http://localhost:8000) and the guided QA app at [http://localhost:8002](http://localhost:8002) remain separate. The demo PostgreSQL instance is internal to Docker.

Open the credential files locally as needed. Substitute the reference date printed by the launcher if reopening an earlier run:

```powershell
$demoKeys = Join-Path $env:LOCALAPPDATA 'StockMesh\Hackathon\2026-12-10'
notepad.exe (Join-Path $demoKeys 'admin-token.txt')
notepad.exe (Join-Path $demoKeys 'shop-23-api-key.txt')
notepad.exe (Join-Path $demoKeys 'shop-24-api-key.txt')
Get-Content (Join-Path $demoKeys 'shop-auth\shop-logins.json') -Raw |
    ConvertFrom-Json | Format-Table username, shop_id, password -AutoSize
```

1. Sign in as **shop23** to open the **Inventory dashboard**. Read predicted demand, the physical and reserved counts, and transferable surplus for **Amul Taaza Milk 500 ml**. Sign out and use **shop24** to show the matching shortage. In **Model comparison**, point out the model and data provenance. The files ending in `api-key.txt` remain available for Swagger and programmatic requests.
2. Open **Network map**, choose **Administrator**, enter the demo admin token, then load product ID **1001**, horizon **7**. Enable **Heatmap** and switch the metric between **Estimated shortage**, **Predicted demand**, and **Recorded unmet demand**. In **Administrator planning preview**, paste `planning.json` and click **Compute preview**. Enable the map's transaction layer for the completed and cancelled shipment records.
3. Open **API documentation**. Execute the allocation endpoint with `allocation.json`, then `contested.json` and `unprofitable.json`. Use `procurement.json` on the procurement endpoint, and `planning.json` on the logistics endpoint. Enter the admin token in each operation's `X-Admin-Token`. In **Authorize**, enter only the raw shop key to test a shop-scoped route.
4. Open **Business analytics**, select **Administrator**, clear **Shop ID** for network reporting, enter the admin token, and click **Load report**. Compare **Financial**, **Transactions**, and **Logistics**. Export settlements if a downloadable artifact is useful to the audience.
5. Open **Digital twin**. To show the verified run immediately, enter the admin token and open experiment `5da78321-ee1c-46e1-bb1c-8397f26fb5dc` in the December 10 demo. To regenerate it, select **Supplier disruption**, 4 shops, 1 product, 5 days, 2 replications, seed 42, and all four strategies. Click **Run experiment**.

For a live recheck, run `.\.venv\Scripts\python.exe scripts\verify_hackathon_browser.py` after setup. It opens the running frontend in headless Edge and writes the simulation report beside the local scenario payloads. All trades, payments, inventory changes and simulation outcomes in the demo are fictional.

## Verdict

**GO for the scoped local hackathon demo.** The isolated PostgreSQL workflow has fresh inputs, actual forecasts, read-only candidate and planning APIs, verified pricing and capacity, an auditable completed transaction, functioning analytics and a reproducible digital-twin comparison. The presentation can use the existing dashboards and Swagger. Road-distance claims, real financial impact, and production readiness remain outside the verified scope.
