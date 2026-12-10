# Phase 8 progress

Branch: `ananya-optimization`. Phases 4–7 are present as existing working-tree changes alongside committed Phases 1–3.

## Repository preflight

Reviewed the forecast, analytics, optimization and execution entry points, migration runner, synthetic Pune data generator, static dashboards, API authentication and test suite. The existing PostgreSQL/PostGIS test binary is available locally. Docker Desktop's Linux engine is unavailable. The model directory is absent in this checkout, so the simulation will have to explicitly identify its forecasting implementation and artifact provenance.

Preflight on 10 December 2026 passed **203 tests**, with three PostgreSQL-dependent skips and three existing OR-Tools SWIG warnings. Both existing offline Chrome checks ran. This verifies the working tree before Phase 8 changes. The full native database checks will be repeated in the final audit.

## Milestones

| Milestone | Status |
| --- | --- |
| 8A twin and replay | Complete. Three deterministic tests passed. |
| 8B strategies | Complete. A, B and C passed their paired tests. D runs through the 8C bridge. |
| 8C production integration | Complete on the deterministic Pune replay. |
| 8D comparison | Complete. All 37 cumulative simulation and routing tests passed. |
| 8E sensitivity and scale | Complete. Eleven scenarios, ten sensitivity dimensions and 10/20/50/100-shop experiments measured. |
| 8F dashboard and reports | Complete. Admin-only bounded worker API, static dashboard, CSV/JSON outputs, browser test. |
| 8G audit | Complete. Full SQLite/PostgreSQL/PostGIS regression suite and replay reconciliation passed. |

The initial test uses a small deterministic replay before introducing strategy-specific decisions. Simulation storage is isolated from the operational database URL.

8A adds `simulation/world.py` and `simulation/twin.py`. The replay uses the repository's seeded Pune history, an ordered event queue, expiry-aware lots, protected stock, supplier capacity, committed cash, and stock and cash journals. `tests/test_simulation_twin.py` passed all three cases. The configurable scenario data and future demand are created before any strategy runs.

8B adds competent independent reorder policies and an actual Phase 1–2 redistribution strategy. The existing forecasting fallback and stock analysis functions receive only closed-day observations. All six tests passed, covering identical demand, an adversarial future-data check, participation and uneconomic transfer rejection. The small C replay covers recipient demand without a supplier receipt during that window.

8C adds `simulation/execution.py`, with a private SQLite database and a thread-local historical clock. One integration test passed using actual Phase 1–5 plans and commands and Phase 6–7 projections. It observed both a verified transfer and supplier receipt, reconciled every Phase 5 payment entry, and left the configured operational database path untouched.

8D adds `simulation/evaluation.py`. It publishes each replication, separate summaries and paired 95% Student-t intervals. Ablations switch off redistribution, collective procurement or routing consolidation independently. The deterministic tests compare repeated economic outcomes while excluding wall-clock runtime from the equality check.

8E added `simulation/studies.py` and `simulation/cli.py`. All eleven configured stress/scenario presets and ten sensitivity controls ran with paired seeds; the scalability sweep ran the complete D strategy at 10, 20, 50 and 100 synthetic shops. Raw run reports and SQLite ledgers are under ignored `.venv/phase8-measured/`, not checked in. Larger runs surfaced genuine bounded-routing/re-optimization rejections and solver uncertainty; they are included as negative findings in `EVALUATION_REPORT.md`.

8F added an admin-authorized API with a separate Python child process, persisted progress and cancellation, worker lock, request budgets, and reports. Worker environment deliberately replaces `DATABASE_URL` with a job-local SQLite file. The static page uses the repository's locally vendored Chart.js. Browser/API integration tests verified auth, job completion, CSV/JSON downloads, cancellation, and that the operational SQLite database was unchanged. Worker admission was hardened to acquire a cross-process lock before returning HTTP 202.

8G final pass: **222 passed** in 49.77 seconds with no skips. The run included SQLite, native PostgreSQL execution concurrency, PostGIS migration/spatial query, PostgreSQL analytics, Chrome screenshots/smoke tests for map/analytics/simulation dashboards, and existing forecast/inventory regressions. Three existing OR-Tools SWIG binding deprecation warnings remain. SQLite replay audits inventory against Phase 5 movement records, Phase 5 settlement against Phase 7 financial analytics, and Phase 6 map stock against replay stock. Native PostGIS and test PostgreSQL clusters were local disposable test services; Docker Engine was unavailable. See `FINAL_SYSTEM_REPORT.md` for exact results and boundaries.

8E adds an explicitly invoked CLI for eleven scenario presets, ten one-factor controls, and 10-, 20-, 50- and 100-shop stress cases. Both scenario runner tests passed. The measurement batch writes each fully evaluated case before starting the next case.
