# StockMesh Phase 8 final system report

## Outcome

Phase 8 now has a working isolated synthetic digital twin, policies A–D, three D ablations, paired statistical comparisons, scenario/sensitivity/scalability runners, an admin-only experiment API, a static dashboard, downloadable reports, and independent replay reconciliation. Phases 1–7 are used through their actual services where the D strategy is concerned; Kunal's forecasting code was not rewritten. No production database migration or production-data modification was made for Phase 8. No commit, push, or merge was made.

The workspace was already on `ananya-optimization`. It contained substantial uncommitted Phases 4–7 work before Phase 8. That work was preserved. Git status therefore remains modified/untracked; this was not treated as a clean-branch checkout.

## Implementation files

New Phase 8 implementation:

- `src/stockmesh/simulation/world.py` — bounded configuration, synthetic world, deterministic exogenous events and world fingerprint.
- `src/stockmesh/simulation/twin.py` — ordered event simulation, batch-level inventory, expiry, budgets, cash and stock journals, conservation validation.
- `src/stockmesh/simulation/strategies.py` — A/B/C policies and shared production request helpers.
- `src/stockmesh/simulation/execution.py` — private SQLite replay and adapters to actual Phase 1–7 services; reports a cross-phase audit.
- `src/stockmesh/simulation/evaluation.py` — KPI calculations, paired statistics, confidence intervals, ablations and report CSV.
- `src/stockmesh/simulation/studies.py` — named stress scenarios, sensitivity and scale studies with atomic per-case reports.
- `src/stockmesh/simulation/cli.py` — explicit bounded CLI entry points.
- `src/stockmesh/simulation/jobs.py` — bounded worker subprocess, cancellation, progress persistence and cross-process admission lock.
- `src/stockmesh/api/simulation_routes.py` — administrator-protected read-only experiment control and report downloads.
- `src/stockmesh/static/simulation.html`, `simulation.css`, `simulation.js` — static dashboard using the existing locally vendored Chart.js.
- `src/stockmesh/services/replay_clock.py` — context-local historical clock for the replay only.
- `tests/test_simulation_*.py`, `tests/frontend/simulation_smoke.mjs` — world/policy/evaluation/API/production replay/browser tests, including child-process lock exclusion.

Phase 8 also extends `src/stockmesh/api/app.py` to mount the simulation router; `.gitignore` to omit local experiment artifacts; and replay-aware paths in the existing `src/stockmesh/services/analysis.py`. `README.md`, `ARCHITECTURE.md`, `OPTIMIZATION.md`, `INTEGRATION.md`, and `DEVELOPMENT_LOG.md` link and describe the new experimental layer. The larger working tree also contains earlier Phase 4–7 modules/documents/migrations from this same branch; they are not Phase 8 additions.

## End-to-end demonstration and integrity

`tests/test_simulation_execution.py::test_production_replay_settles_transfers_and_procurement` exercises the seeded synthetic Pune fixture through forecasting/inventory analysis, eligible network construction, Phase 2 allocation, Phase 3 supplier selection, Phase 4 route plan, Phase 5 versioned approvals/reservation/dispatch/OTP handover/delivery/settlement, Phase 6 map read, and Phase 7 financial report.

The integration test verifies:

- Actual peer transfers and supplier receipts occurred in the four-day replay.
- The same transfer quantity is counted in both transaction and twin movement records.
- Phase 5 has one reconciled payment record per settled line and its sum agrees with Phase 7 settled value; outstanding amount is zero.
- Phase 6 observed shop/product stock equals the replay's inventory after synchronization.
- Twin inventory and cash audits pass.
- A `DATABASE_URL` pointing at the operational SQLite path remains unused and no such file is created; replay storage is under the per-run private directory.

The original test network contains synthetic rows only. The API isolation test snapshots the operational fixture before and after a dashboard experiment and asserts it is unchanged. Reproducibility tests compare same-seed world fingerprints and paired demand event streams. No future demand is passed into the forecasting call; policies see only closed-day history and current inventory. Simulated proposed orders are distinguishable from supplier receipts and in-transit goods.

## Dashboard and API

`GET /dashboard/simulation` serves the interface. Admin-token-protected endpoints are:

- `POST /admin/simulations` — start bounded experiment; 202 accepted, 409 if a worker is already active, 422 for invalid/out-of-budget requests.
- `GET /admin/simulations/{job_id}` — persisted status/progress.
- `POST /admin/simulations/{job_id}/cancel` — cooperative cancellation.
- `GET /admin/simulations/{job_id}/report.json` and `/report.csv` — completed report download.

Example request and report contracts are in `INTEGRATION.md`. Workers replace the process `DATABASE_URL` with an experiment-local SQLite URL and pin spatial behavior to offline Haversine. Experiment GETs never train a model, refresh production alerts, mutate stock, or create external obligations. One active worker is allowed across server processes. The API request budget is stricter than the explicit CLI study budget; a worker is killed after its wall-clock limit.

Chrome smoke tests verified simulation execution, progress, comparison rendering, chart selection, CSV download and mobile layout; map and analytics frontend checks also passed. Captured screenshots:

- [Simulation dashboard](.venv/phase8-dashboard-final.png)
- [Network map regression view](.venv/phase8-map-final.png)
- [Business analytics overview](.venv/phase8-business-overview.png)
- [Business analytics demand view](.venv/phase8-business-demand.png)

The screenshots and raw benchmark artifacts are ignored local files under `.venv/`; they are not packaged deliverables in Git. The UI consumes measured response data and labels simulation outputs synthetic.

## Reproducible results

The full 5-replication strategy/ablation result and scenario, sensitivity and scale measurements are reported in [`EVALUATION_REPORT.md`](EVALUATION_REPORT.md). Key finding: in the tested 5-day, 2-shop, 1-product seeded case, A and B fulfilled all demand and D had a paired mean contribution margin **₹31.588 lower than A** (95% CI [−₹34.5911, −₹28.5849]); fulfilment was equal. The experiment therefore does not support a claim that the integrated policy outperformed the competent baseline. The ablation results and their limits are also documented.

At 20/50 shops bounded routing and supplier MOQ revalidation rejected the complete transaction group; at 100 shops Phase 2 allocation and Phase 3 procurement returned `UNKNOWN` within the configured time limit. Individual fallback still served most demand. These are explicit limitations visible in the output, not hidden solver substitutions or optimality claims. Measured elapsed time was 2.026 sec at 100 shops for the one-day, one-product, one-replication synthetic run on this machine; it is not an API-latency or production throughput guarantee.

## Verification

Final command used the existing Python 3.14 installation, existing dependency paths, workspace-local `.pytest-tmp`, fresh disposable PostgreSQL databases, `STOCKMESH_REQUIRE_POSTGIS=1`, and installed Chrome:

```powershell
py -3.14 -m pytest -q -rs
```

Final result: **222 passed, 0 failed, 0 skipped, 49.77 seconds**. Three existing OR-Tools SWIG deprecation warnings remain. The suite includes forecasting/inventory regressions, all Phase 1–7 tests, Phase 8 tests, all three Chrome dashboard smoke tests, SQLite, native PostgreSQL execution concurrency, PostgreSQL analytics, and the PostgreSQL 16/PostGIS spatial migration and query path. It does not merely infer PostgreSQL support from SQLite.

Docker Desktop's Linux engine is unavailable on this host, so Docker compose startup/volume-preserving image transition was not verified in this Phase 8 pass. A pre-existing locally installed PostgreSQL 16/PostGIS test server was available and used. No public OSRM/tile calls or live external supplier/payment systems were used. OSRM production behavior is outside the Phase 8 simulation tests; Phase 4's mocked/offline routing tests remained green.

## Launch locally

With project dependencies installed and local data already migrated/seeded as needed:

```powershell
$env:STOCKMESH_ADMIN_TOKEN = "local-development-secret"
python -m stockmesh.cli serve
```

Browse to `http://127.0.0.1:8000/dashboard/simulation`, enter the admin token, and start a bounded run. For CLI output independent of the API:

```powershell
python -m stockmesh.simulation.cli run .\data\phase8-demo --days 3 --seed 42 --replications 3 --ablations
```

Choose a new output directory. CLI artifacts include JSON/CSV reports, the generated synthetic inputs and isolated private SQLite ledgers. They are not production database records.

## Remaining limitations

- Experiments use integer synthetic `pack` units, a Pune-like network and generated suppliers/prices/rate cards. They are not calibrated to real stores, retailer-specific willingness, demand censoring patterns, or actual wholesale/freight quotes.
- In this checkout the deployable trained forecasting artifact is absent; strategy B and the production replay explicitly identify the existing moving-average fallback. This benchmark does not establish trained-model performance.
- D composes the production modules but adapts them to bounded synthetic supplier and fleet records. Its Phase 1→5 stages remain sequential and cannot guarantee a global multi-period optimum. Delayed supplier response/route infeasibility can withhold a group and send nonparticipants/unapproved demand through independent procurement.
- Demand is fully exogenous and pre-generated; shopper substitution, price elasticity, competition, weather, endogenous price changes, labor, rent/tax, and market entry are not modeled. Contribution is not net profit.
- The scenario sweep is configurable but does not model every combination; sensitivity is one-factor-at-a-time, not a full factorial design. Scale runs use one product/one day/one replication and are diagnostic, not capacity certification. Memory is recorded as process high-water mark, not isolated run RSS. API latency and PostGIS query performance were not benchmarked here.
- The dashboard worker is single-worker and filesystem-coordinated. A distributed experiment queue, retention policy, multi-node storage and experiment artifact authorization by individual shop do not exist. Experiments are currently admin-only.

No Phase 8 production schema changes were necessary. Phase 8 is complete as a measured, isolated prototype; the 20+ shop routing/solver limitations and absence of real calibrated inputs should be resolved before interpreting any simulated economic result as business guidance. Phase 8 did not introduce Phase 9 work.
