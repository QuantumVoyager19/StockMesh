# StockMesh digital twin

Phase 8 is an isolated synthetic experiment harness. It does not write to the configured retailer database, create real purchase orders, execute real transfers, dispatch vehicles, or process payments.

## Architecture

- `simulation/world.py` builds a deterministic synthetic Pune network from the repository's `generate_fresh_demo_dataset`, original shop/product fixtures, and a named set of synthetic supplier profiles. It materializes the entire external customer-demand and supplier-disruption streams before a strategy runs. A world fingerprint lets paired strategies prove that they used the same inputs.
- `simulation/twin.py` is the event-driven experiment environment. It uses a timestamp/sequence priority queue, FEFO batch sales, batch expiry, customer sales and lost sales, stockouts, supplier lead time/cancellation, budgets, reservations, transit lots, cash/stock journals, and conservation checks. Pack is the standardized experimental quantity. Financial journal amounts are integer paise.
- `simulation/strategies.py` implements A/B/C policy adapters and uses production forecasting, inventory analysis, Phase 1 graph, and Phase 2 allocation functions where specified.
- `simulation/execution.py` is the D bridge. For each replication it creates a new, private SQLite ledger, runs the existing Phase 1–5 plan/proposal/approval/reservation/schedule/dispatch/delivery/settlement services, refreshes Phase 6 map reads, and checks Phase 7 settlement analytics. The replay clock scopes the date override to this simulation. The original operational database URL is not used by the worker.
- `simulation/evaluation.py` computes run metrics, summary statistics, paired comparisons, confidence intervals, ablations and CSV output.
- `simulation/studies.py` and `simulation/cli.py` provide explicitly invoked scenario, sensitivity and scalability experiments, checkpointing results after each case.
- `simulation/jobs.py`, `api/simulation_routes.py`, and `static/simulation.*` provide bounded, administrator-only background execution and the static dashboard. Each worker has a job directory and isolated DB, a process-level lock, a cancellation flag, an eight-minute worker ceiling, and a limited request budget. Jobs/reports are experimental artifacts, not operational business records.

## Strategies

| ID | Policy |
| --- | --- |
| A | Traditional independent reorder policy using historical demand average, safety stock, lead time and budget-aware replenishment. |
| B | Existing production forecasting fallback over closed-day history, production safety stock and independent supplier purchasing. |
| C | B plus production Phase 1 candidate graph and selected Phase 2 allocator, with independent procurement and no Phase 5/pooled logistics workflow. |
| D | Actual Phase 1–5 pipeline: inventory analysis, graph and allocation, Phase 3 CP-SAT supplier plan, Phase 4 route plan, and Phase 5 approval, reservation, dispatch, verified delivery and simulated settlement; Phase 6 and 7 reads are checked in the closing audit. |

Three D ablations disable peer transfers, collective procurement, or consolidated routes individually. These isolate the observed policy contribution; they do not claim the remaining components are otherwise globally reoptimized.

All strategies share the same prefabricated demand and supply disruption arrays for a given seed. Only historical/closed data are exposed to a policy. Demand is distinct from fulfilled sales; unmet demand is recorded at customer event time. Shopkeeper participation uses a separate keyed random stream. A rejected or partial production proposal uses the conservative individual supplier fallback for shops outside the approved group.

## Measures and formulas

- Fulfilment rate = fulfilled customer packs / requested packs. If no requests, the metric is unavailable (`null`), not 0%.
- Unfulfilled quantity = requested less fulfilled packs. Stockout duration sums periods with no unreserved, unprotected stock by shop/product.
- Gross retail margin = recorded retail sales value − FIFO acquisition cost of packs sold. B2B transfer value is an internal network movement and is not added to external retail revenue.
- Contribution margin = gross retail margin − recorded procurement − transport − platform expenses − recorded expiry/waste cost. This is not net profit: staffing, rent, energy, tax and other overheads are absent.
- Closing cash is reconciled to opening cash plus external retail inflows and journaled procurement/freight/platform outflows. Closing stock value and in-transit value are reported separately and included only once in the network asset check.
- Inventory turnover = acquisition-cost value sold / average opening and closing on-hand inventory value. Missing denominators are null.
- Paired difference for seed `s` = metric(strategy, `s`) − metric(comparator, `s`). 95% intervals use Student-t over paired seed differences; a single replication has no interval. Relative changes are omitted for zero/nonpositive denominators and runtime metrics.
- “Supplier fulfilment” and “on time” are only defined against simulated supplier orders/deliveries. These do not measure a real vendor.

Each run includes diagnostic solver statuses, validation flags, world fingerprint, and an execution audit. A failed/incomplete plan is not silently called completed. Runtime is wall time on the executing machine, not a portable algorithm guarantee.

## Running locally

Install the project and development dependencies following `README.md`. From PowerShell:

```powershell
$env:STOCKMESH_ADMIN_TOKEN = "local-development-secret"
python -m stockmesh.simulation.cli run .\data\phase8-small --days 3 --seed 42 --replications 3 --ablations
python -m stockmesh.simulation.cli study scenarios .\data\phase8-scenarios --days 2 --seed 42 --replications 2
python -m stockmesh.simulation.cli study sensitivity .\data\phase8-sensitivity --days 2 --seed 42 --replications 2
python -m stockmesh.simulation.cli study stress .\data\phase8-scale --days 1 --seed 42 --replications 1 --search-seconds .2
python -m stockmesh.cli serve
```

Use a new output directory for every CLI run. It contains a JSON report, CSV report, synthetic inputs, and private SQLite ledgers. Large sweeps are never launched by dashboard GET requests. API work is bounded more tightly than CLI studies.

Open `/dashboard/simulation`. The `POST /admin/simulations` endpoint accepts `experiment` (validated scenario, strategies, replication count, solver selection, limits, and optional ablation) and optional one-factor `sensitivity`. Status is available at `/admin/simulations/{id}`, cancellation at `/admin/simulations/{id}/cancel`, and downloads at `/admin/simulations/{id}/report.json` and `.csv`. All require the administrator token and return private/no-store cache behavior. Reports are local synthetic experiment outputs.

## Isolation and limits

The worker inherits no `DATABASE_URL`; it sets a job-local SQLite URL and pins the spatial backend to Haversine. D's replay database is separately created in the job directory, populated only from the synthetic world, then migrated through the real application migration runner. Replay services use a context-local clock. The API worker serializes experiments across server processes through a filesystem lock; a job is rejected with 409 if another is active. A host crash releases the OS lock; an interrupted job remains incomplete rather than being reported successful.

Simulation currently models pack quantities as whole units; production fractional units are not represented. Product/supplier catalogs, initial prices, customer events, retail sell-through, budget, route rate cards and emission/loss assumptions are synthetic; the synthetic data are not retailer forecasts. The D bridge follows production service constraints, but has a simplified experimental fleet/supplier adapter. Only suppliers with same-day simulated availability enter the short Phase 5 route window; delayed/cancelled suppliers are vetoed and retried by the normal next-day policy. Nonparticipants are handled by individual fallback. Phase 1–5 plans are sequential, not a single global optimizer. The event engine currently represents one regional Pune-like experiment; real distributions, willingness, service delays and customer choice require calibration.

See [`EVALUATION_REPORT.md`](EVALUATION_REPORT.md) for the completed synthetic run values and [`FINAL_SYSTEM_REPORT.md`](FINAL_SYSTEM_REPORT.md) for verification boundaries.
