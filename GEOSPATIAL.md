# Phase 6 geospatial intelligence

## Launch the synthetic map on Windows

Run these commands from the repository root in an activated development environment with `stockmesh` installed. The fixture command requires a new directory and uses the existing synthetic Pune generator. It prints the SQLite URL and writes a current planning request. It uses the deterministic moving-average forecast configuration from the existing benchmark.

```powershell
$fixture = ".venv/geo-map-$PID"
python scripts/demo_geospatial.py $fixture
$env:DATABASE_URL = "sqlite:///$fixture/benchmark.sqlite"
$env:STOCKMESH_SPATIAL_BACKEND = 'haversine'
$env:STOCKMESH_ADMIN_TOKEN = [guid]::NewGuid().ToString('N') + [guid]::NewGuid().ToString('N')
python -m stockmesh.cli serve --host 127.0.0.1 --port 8000
```

Open [the network map](http://127.0.0.1:8000/dashboard/map), select Administrator, enter the token from the same PowerShell session, and load the map. Use product `1001` and the seven-day horizon to inspect milk demand, transferable surplus and predicted shortage. Under Administrator planning preview, paste the generated `planning.json` and select **Compute preview**. Candidate edges, transfers, supplier purchases and the planned route come from Phases 1–4. The fixture uses explicit synthetic supplier terms and a Haversine travel matrix, so route lines are dashed.

Use a separate new directory with `python scripts/demo_geospatial.py .venv/geo-delivered --simulate-delivery` to exercise the existing Phase 5 simulation. Point `DATABASE_URL` at that directory's `benchmark.sqlite` and restart the demo API. The completed transaction layer shows accepted and in-transit quantities. `simulation.json` contains the audit stages and stock and settlement totals. To see each live stage and the refreshed recipient inventory, run `test_preview_and_live_transaction_projection` in `tests/test_geo.py`. That test reads the map API after approval, after dispatch and after verified delivery. `test_cells_suppress_small_groups_and_keep_mixed_units_separate` shows opportunities on a larger synthetic cohort. The standard two-shop Pune network falls below the privacy threshold.

Existing datasets initialize Phase 6 through `python -m stockmesh.cli migrate` and `python -m stockmesh.cli alerts`, or the existing `POST /admin/alerts/refresh`. The existing `POST /shops/{shop_id}/alerts/refresh?horizon_days=14` accepts an explicit requested horizon. The scheduler still requests seven days. The analysis service can increase the effective horizon to accommodate the product's replenishment lead time. Map horizon filters match the stored effective horizon.

## Architecture and spatial storage

| Layer | Source and semantics |
| --- | --- |
| Business markers | Existing `shops.latitude` and `shops.longitude`; product data from `shop_products`, `inventory` and `geo_analytics`. |
| Nearby and distance | `services/spatial.py` uses PostGIS geography or existing Phase 1 Haversine, with backend provenance. Nearby roles use a current fresh product snapshot. |
| Forecast and shortage layers | `services/geo_layers.py` reads the latest persisted snapshot for each shop product and effective horizon. Stock is the observed current value. |
| Unmet demand and opportunities | `unmet_demand` observations plus daily shortage snapshots, grouped by canonical product and standardized unit. |
| Candidate edges and proposals | The explicit administrator preview consumes the Phase 1 NetworkX graph, Phase 2 allocations, Phase 3 supplier orders and Phase 4 validated routes. |
| Execution | Stored Phase 5 transaction, version, participant, approval, shipment and inventory results. Only authorized transfer lines and associated coordinates are projected. |

Migration `007` on both PostgreSQL and SQLite creates the `geo_analytics` read model, a horizon/day lookup index and a shop latitude/longitude index. The primary key is `(shop_product_id, horizon_days, recorded_day)`. `recorded_day` uses UTC and `captured_epoch` uses Unix milliseconds. Existing product records supply the standardized unit. The alert refresh captures the stock movement watermark before analysis and writes the output in its existing transaction. An older concurrent refresh cannot replace a newer snapshot for the same key. Stock, reservations, backorders or a changed movement watermark invalidate the forecast-derived map values until refresh. A forecast flagged fresh by upstream also ages out after two days. Historical charts use the daily captured shortage observations. The map keeps only the latest daily write per effective horizon.

Migration `008_postgis.sql` is optional and runs only on PostgreSQL when `STOCKMESH_SPATIAL_BACKEND=postgis`. It uses `CREATE EXTENSION IF NOT EXISTS postgis` and adds `ix_shops_geography`, a GiST index on a range-guarded WGS84 `geography` expression. Latitude and longitude remain the source columns. Null or invalid coordinates never become spatial points. A permissions or extension availability failure leaves migration `008` pending, while the ordinary schema commits. If the database owner installs PostGIS separately, the schema and index must be visible on the application's search path. The migration role needs permission to create the index.

PostGIS radius queries use `ST_DWithin`, in metres, and rank matches by `ST_Distance` on the WGS84 spheroid. `haversine` explicitly selects the spherical approximation on PostgreSQL or SQLite. The fallback prefilters by latitude and longitude, handles antimeridian wrapping and ranks exact Haversine results. Boundary comparisons in the Pune fixture use a 0.6% radius band, or 30 m at 5 km. The two formulae may classify stores differently within that band. All GeoJSON positions are `[longitude, latitude]`. Calls that pass an array to Leaflet's `LatLng` use `[latitude, longitude]`. Spatial search distances are geographic point-to-point estimates. Phase 4 supplies road distance and duration separately. [PostGIS ST_DWithin](https://postgis.net/docs/ST_DWithin.html)

### Safe development Compose upgrade

`compose.yaml` keeps PostgreSQL major version 16, `/var/lib/postgresql/data` and the named `stockmesh-postgres-data` volume. The Phase 6 default is `postgis/postgis:16-3.5-alpine`. Both Compose API services and `db-init` default to `postgis`. Standalone Python defaults to `haversine`. Set `STOCKMESH_POSTGRES_IMAGE=postgres:16-alpine` and `STOCKMESH_SPATIAL_BACKEND=haversine` to run the ordinary PostgreSQL development image on a database without an installed extension. A PostgreSQL volume that already has PostGIS objects should stay on a compatible PostGIS-enabled image even when the app uses Haversine. [PostGIS Docker image](https://github.com/postgis/docker-postgis)

1. Confirm the existing server is PostgreSQL 16, inspect the current Compose volume and record the old image. Stop application writers while making the migration backup.
2. On the current working container, create and copy a PostgreSQL custom-format backup. The container writes the binary dump directly to a file, so PowerShell output encoding has no effect.

   ```powershell
   docker compose --profile media stop api api-media
   docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f /tmp/stockmesh-before-postgis.dump'
   docker compose exec -T postgres pg_restore --list /tmp/stockmesh-before-postgis.dump
   docker compose cp postgres:/tmp/stockmesh-before-postgis.dump ./stockmesh-before-postgis.dump
   ```

3. Confirm the dump is readable and rehearse the image change with a restored copy before upgrading important data. Keep the volume and the existing Compose project name. Start the new service on the existing volume with `docker compose up -d postgres`.
4. If the application role cannot install the extension, connect with an authorized database administrator and run `CREATE EXTENSION IF NOT EXISTS postgis;` in the existing StockMesh database. Run `docker compose run --rm db-init` and start the API with `docker compose up -d --build api`.
5. With the admin token, check `GET /admin/geo/status` for `backend: postgis_spheroid` and `indexed: true`. Rerunning the migrations is safe. If you need to suspend PostGIS use while investigating, select `haversine` with the compatible image and retain the database volume and backup.

## HTTP contract

Send `X-Admin-Token` to `/admin/geo/*` and `Authorization: Bearer <shop-api-key>` to `/shops/{shop_id}/geo/*`. The map uses the existing admin and shop authentication. Authenticated map responses have `Cache-Control: private, no-store`. `/dashboard/map` and `/geo/config` serve the public shell and tile configuration. No business data is embedded in the page.

| Method and path | Result |
| --- | --- |
| `GET /admin/geo/status` | Configured spatial mode, active backend, index availability and diagnostics. |
| `GET /admin/geo/businesses`, `/admin/geo/nearby` | Filtered points with shop/product details and snapshot freshness. Nearby requires `latitude`, `longitude` and `radius_km`. |
| `GET /admin/geo/distance` | `distance_m`, `spatial_backend`, `road_distance`; accepts `from_latitude`, `from_longitude`, `to_latitude`, `to_longitude`. These may include a known supplier coordinate. |
| `GET /admin/geo/heat`, `/admin/geo/opportunities` | Named heat metric or historical opportunity cells. Admin heat supports `grouped=true` and `cell_degrees`. |
| `POST /admin/geo/preview` | Read-only candidate, allocation, procurement and route layers. Body contains `planning` (the existing `LogisticsRequest`), optional `filters` (`MapFilters`) and `max_connections` (1–500, default 150). Supplying a request is the only map operation that reruns solvers. |
| `GET /admin/geo/transactions` | Transaction connections, authorized route geometry and ordered stops from saved transaction plans. |
| `GET /shops/{shop_id}/geo/businesses`, `/heat` | The authenticated shop's location and product information. |
| `GET /shops/{shop_id}/geo/neighbourhood`, `/opportunities` | Generalized competitor cell summaries. |
| `GET /shops/{shop_id}/geo/transactions` | Transaction lines where the shop is the source or recipient. |

Business and heat filters include `product_id`, `category`, `shop_id`, `city`, `name`, `role`, `freshness` and `horizon` (1, 7, 14 or 30). Bounding box filters use all four of `west`, `south`, `east`, `north`. Radius filters allow up to 100 km. Dates are inclusive and at most 90 days. Point filters apply dates to the latest forecast as-of date and recorded unmet demand. Opportunity queries aggregate records over the requested date window. Transactions accept `status`, `transaction_id`, product, category, shop, viewport and creation dates. `approved` projects Phase 5's current-version approvals before reservation. `limit` defaults to 100 with a maximum of 500, `offset` ranges from 0 to 10,000 and `metadata.has_more` indicates a further page. Transactions return at most 25 transactions and 500 features per page. Whole-cell aggregation requires a cohort at or below 10,000 mapped shops. Approximate radius searches reject broad bounding boxes above 20,000 candidates. Constrain the viewport when those limits are hit.

The GeoJSON response uses `FeatureCollection` with `features` and `metadata`. Each feature has `id`, `geometry`, and layer-specific `properties`. `Point`, `LineString` and nonzero closed `Polygon` geometries are validated even when the planner supplies the coordinates. An empty collection has `features: []`. For example, this excerpt of the synthetic business response shows the coordinate and product contract.

```http
GET /admin/geo/businesses?product_id=1001&horizon=7
X-Admin-Token: <token>
```

```json
{
  "type": "FeatureCollection",
  "features": [
    {
      "type": "Feature",
      "id": "shop:1",
      "geometry": {"type": "Point", "coordinates": [73.8567, 18.5204]},
      "properties": {"kind": "shop", "shop_id": 1, "status": "surplus", "synthetic": true}
    }
  ],
  "metadata": {"spatial_backend": "sqlite_haversine", "horizon_days": 7, "has_more": false}
}
```

Each shop feature's `products` includes product ID, unit, observed stock, predicted demand, shortage, surplus, severity, source dates, confidence and provenance. The preview adds proposed quantities, solver status, source forecast dates, geometry provenance and rejection reasons. Supplier pricing and quoted landed costs appear only in the admin preview. Participants see their own approved/confirmed transaction line information and may access its economics through the existing Phase 5 detail endpoint. Acquisition costs, private budgets, customer data and business margin thresholds are excluded from map projections.

## Heatmaps, neighbourhoods and privacy

| Metric | Formula / meaning |
| --- | --- |
| `surplus` | Existing safety-stock- and reservation-aware transferable inventory. |
| `shortage` | Existing projected shortage quantity. |
| `predicted` | Existing forecast for the selected effective horizon. |
| `severity` | `min(shortage / target_inventory, 1)` for a positive target, or zero for a fresh zero-target observation. |
| `unmet` | Sum of recorded unmet demand within the period, with its own provenance. Missing observations produce no point. |
| `expiry_surplus` | An empty layer with a diagnostic until reliable batch expiry data exists in inventory. |

The point legend maps absolute quantity `q` to intensity `q / (q + 10)` using the product's standardized quantity unit. Severity already ranges from zero to one and is unitless. The Leaflet heat blur is visual smoothing around observed points. It adds no observations. Grid cells use latitude/longitude rectangles, default `0.05°` per side. Aggregation keys combine cell, canonical product and standardized unit. A cell sums compatible forecast, shortage, unmet and surplus quantities and computes coverage as fresh contributors divided by available contributors. It reports imbalance as shortage minus transferable surplus. Spherical cell area is `R² × Δlongitude × (sin(north) − sin(south))`, with angles in radians and `R` in kilometres. Demand intensity per square kilometre is exposed for positive area. Availability is cell-local. Estimated shortage business-days are distinct from recorded unmet-demand business-days. Potential opportunity cells require sufficient observed businesses and at least one business with unmet demand on two or more distinct days.

`STOCKMESH_GEO_MIN_PARTICIPANTS` defaults to three and can be raised to 100. Each exposed cell must meet the threshold for its metric. Shop cohorts use fixed whole cells and exclude the viewer's own shop. Shop responses provide participation bands, coarse coverage and severity with no exact competitor points, counts or quantities. Shop viewport changes include complete cells to limit differencing. A shop can see coordinates relevant to its transaction through the existing participant projection. Full shared route geometry is administrator-only because it can reveal unrelated stops. The current database has no supplier location registry or partner-offer visibility policy. Supplier and depot positions come from explicitly supplied authorized logistics plans. Shop-level matching exposes neither competitor coordinates nor request-scoped supplier catalogues. Administrative filtering uses the existing city field.

## Tiles and route geometry

The dashboard uses vendored Leaflet 1.9.4, Leaflet.heat 0.2.0 and Leaflet.markercluster 1.5.3. The static assets include their licenses. It works with no tiles, has a keyboard-accessible map and a textual table, and refreshes visible data every 60 seconds when the tab is visible. Filters and viewport changes are debounced. In-flight fetches abort on newer requests, and credentials live in page memory.

Set `STOCKMESH_TILE_URL` and `STOCKMESH_TILE_ATTRIBUTION` for a provider approved for the intended audience. Use an HTTPS or same-origin tile template with `{z}`, `{x}`, `{y}`. The browser can see this URL, so keep credentials out of it. The OpenStreetMap community example uses `https://tile.openstreetmap.org/{z}/{x}/{y}.png` and `© OpenStreetMap contributors`. Its policy requires attribution, appropriate browser identification and normal HTTP caching. Use an appropriately provisioned provider for larger deployments. Tile errors leave the authorized data layers accessible. [OpenStreetMap tile usage policy](https://operations.osmfoundation.org/policies/tiles/)

Phase 4 uses the operator-defined `STOCKMESH_OSRM_URL` and passes only ordered coordinates to the approved provider. Choose `matrix.provider=osrm` with `include_road_geometry=true` in the planning request to request road geometry. The Table API supplies validated directed costs and durations. The Route API takes the existing stop sequence, with a bounded timeout and a small five-minute-bucket cache. Geometry neither reorders stops nor replaces the cost/duration matrix. Missing or invalid road geometry renders as a dashed `schematic_stop_sequence`. Only valid OSRM geometry is solid and labelled `osrm_estimated_road`. Explicit Haversine routing and opt-in offline fallback have separate matrix provenance. Use a trusted provider when routing non-public business coordinates. [OSRM API](https://project-osrm.org/docs/v5.24.0/api/)

## Reproduction and measured spatial queries

```powershell
$env:DATABASE_URL = "sqlite:///.venv/pytest-geo-app-$PID.sqlite"
python -m pytest tests/test_geo.py -v --basetemp ".venv/pytest-geo-$PID" -p no:cacheprovider
python -m pytest -q --basetemp ".venv/pytest-regression-$PID" -p no:cacheprovider
python scripts/benchmark_spatial.py --repeat 31
```

For native verification, set `STOCKMESH_GEO_TEST_DATABASE_URL` and `STOCKMESH_TEST_EXECUTION_POSTGRES_URL` to two different empty disposable PostgreSQL databases. Set `STOCKMESH_REQUIRE_POSTGIS=1` to require the actual extension check. Set `STOCKMESH_GEO_TEST_CHROME` to an installed Chrome/Chromium executable with Node.js 22 or newer on `PATH` for the offline browser test. The test starts a loopback API and exercises map interactions against seeded data. To include PostgreSQL in the benchmark, set `STOCKMESH_GEO_BENCH_DATABASE_URL` to an empty disposable database and add `--postgresql`.

Measured on Windows 11, Intel Core Ultra 5 225H, Python 3.14.5 and locally running PostgreSQL 16.16 / PostGIS 3.5.3. Each row is the median of 31 warm searches on the same connection, after a warmup and `ANALYZE`. The common query is a 5 km radius around the synthetic donor coordinates with a 500-row limit. The sets combine seeded Pune-area coordinates, the existing donor location and a nearby synthetic receiver. Times include filtering, ranking and adapter materialization. They exclude network HTTP, model computation and connection establishment.

| Shops | Backend | Matches | GiST in radius plan | Median ms |
| ---: | --- | ---: | --- | ---: |
| 500 | SQLite Haversine | 2 | — | 0.124 |
| 500 | PostgreSQL Haversine | 2 | — | 0.740 |
| 500 | PostgreSQL PostGIS | 2 | Yes | 0.696 |
| 25,000 | SQLite Haversine | 107 | — | 1.472 |
| 25,000 | PostgreSQL Haversine | 107 | — | 16.896 |
| 25,000 | PostgreSQL PostGIS | 108 | Yes | 2.308 |

One point at the 5 km boundary measured 4,983.042 m under PostGIS and 5,002.184 m under Haversine. SQLite here runs in process, while PostgreSQL uses a local server connection. Results measure this workload and machine.

## Verification and synthetic demonstration

The final Windows regression run passed **195 tests** with three OR-Tools SWIG deprecation warnings. The run included the PostgreSQL 16.16 and PostGIS 3.5.3 migration and spatial query check, the two-connection PostgreSQL reservation regression, the corresponding SQLite tests, and the tile-free Chrome smoke test. The existing concurrency assertions are unchanged. Its populated upgrade now expects `007` alongside `006`. A separate native check verified that a restricted role leaves migration `008` pending and that the database owner can install it on retry. Chrome exercised marker clustering, predicted heat, product and name filters, a viewport-filtered preview, popups, dashboard navigation and a 420 px layout. The browser run recorded no uncaught JavaScript exceptions or failing HTTP responses.

The CLI and the synthetic fixtures returned a seven-day predicted demand of 63 donor packs and 61 recipient packs. The planning preview generated one eligible candidate, an allocation of 39 packs, a six-pack procurement order and one feasible consolidated route. The simulated delivery preserved peer-transfer quantities and increased network stock by the six supplier packs. The donor moved from 112 to 73 packs and the recipient from 2 to 47. The completed shipment layer showed 45 accepted and zero in transit. Simulated payments reconciled to 129,598 paise with zero outstanding.

Docker Compose configuration validation passed with the example environment. The Docker Linux engine was unavailable for a container boot or an in-place image upgrade. OSRM and tile integration used offline verification. Supplier locations require an explicit planning request, and geographical distance and historical opportunity indicators carry no business profitability guarantee.

## Phase 6 files

| Area | Files |
| --- | --- |
| Database and runtime | `db/migrations/007_sqlite.sql`, `007_postgresql.sql`, `008_postgis.sql`, `src/stockmesh/db/migrate.py`, `.env.example`, `compose.yaml`, `pyproject.toml` |
| API | `src/stockmesh/api/geo_routes.py`, `geo_schemas.py`, `app.py` |
| Read model and projection | `src/stockmesh/services/analysis.py`, `geo_snapshots.py`, `spatial.py`, `geo_layers.py`, `geo_plans.py`, `geo_features.py` |
| Road geometry | `src/stockmesh/optimization/logistics_matrix.py` |
| Dashboard | `src/stockmesh/static/dashboard.html`, `network-map.html`, `network-map.css`, `network-map.js`, and the vendored `leaflet/` assets and licenses |
| Verification and fixtures | `tests/test_geo.py`, `test_geo_postgresql.py`, `test_geo_browser.py`, `test_execution_concurrency.py`, `test_logistics.py`, `tests/frontend/geo_smoke.mjs`, `scripts/benchmark_spatial.py`, `scripts/demo_geospatial.py` |
| Documentation | `ARCHITECTURE.md`, `INTEGRATION.md`, `OPTIMIZATION.md`, `GEOSPATIAL.md` |
