# Phase 8 evaluation report

All results below are measured runs of the synthetic digital twin on this Windows development host. They do not estimate actual kirana performance. Raw JSON, CSV, input fixture CSVs and per-run SQLite ledgers are in the ignored local directory `.venv/phase8-measured/`; the commands in `SIMULATION.md` reproduce these experiment families. No result has been replaced by a hand-authored KPI.

## Paired strategies and ablations

Configuration: 5 days, 2 synthetic Pune shops, 1 canonical product, seeds 42–46, five paired replications; complete Phase 2/3/4/5 search limit 0.15 seconds. Economic inputs and demand are the same for every policy within a seed. Money below is INR (the stored calculation unit is integer paise).

| Policy | Fulfilment | Unfulfilled packs | Contribution margin INR | Freight INR | Phase 5 groups completed (mean) | Runtime seconds (mean) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A: independent traditional | 100% | 0 | 393.62 | 8.06 | 0 | 0.002 |
| B: existing forecast + independent buying | 100% | 0 | 393.62 | 8.06 | 0 | 0.011 |
| C: Phase 1/2 redistribution + individual buying | 100% | 0 | 365.29 | 6.47 | 0 | 0.023 |
| D: full planning/execution integration | 100% | 0 | 362.03 | 9.47 | 2.6 | 0.480 |
| D without redistribution | 100% | 0 | 393.62 | 8.06 | 0 | 0.206 |
| D with individual procurement | 100% | 0 | 353.51 | 17.39 | 4.8 | 0.630 |
| D with independent routes | 100% | 0 | 388.33 | 9.19 | 0.8 | 0.241 |

For D−A contribution margin, the paired mean was **−₹31.588** (95% Student-t CI **[−₹34.5911, −₹28.5849]**, relative to A **−8.025%**). Fulfilment was equal in this small scenario. D's freight was ₹1.41 higher on average (95% CI [−₹1.54271, ₹4.36271]). This run does not show a network benefit over the competent baseline; the cost of the additional execution paths reduced the measured contribution margin. No successful transfers were needed to meet the tiny selected test demand in the independent baseline.

The D ablation differences against D were: disabling redistribution **+₹31.588** contribution (95% CI [₹28.70259, ₹34.47341]); individual procurement **−₹8.52** (CI [−₹10.58915, −₹6.45085]); and independent routing **+₹26.298** (CI [₹15.31002, ₹37.28598]). Fulfilment stayed at 100% in all three. These are implementation-level ablation observations under one small cohort; they are not universal causal claims. They indicate that this particular synthetic case's transfer/route costs outweighed the measured benefit. Individual procurement performed worse than collective procurement in this paired case, while route consolidation alone did not improve this test's contribution margin.

A and B had identical financial outcomes in this short run because the absent saved model artifact led B to the production `moving_average` fallback and demand was fully met by opening stock. This is explicitly reported, not framed as a forecasting improvement. With no stockouts, the experiment cannot demonstrate improved demand fulfilment.

## Scenario experiment

Eleven configured scenarios were run for 3 days, seeds 42–43, two replications and paired A/D comparisons. Selected D averages:

| Scenario | Fulfilment | Unfulfilled packs | Contribution margin INR |
| --- | ---: | ---: | ---: |
| Normal | 100% | 0 | 197.31 |
| Festival | 100% | 0 | 394.81 |
| Seasonal | 100% | 0 | 179.63 |
| Supplier disruption | 89.56% | 4.5 | 176.93 |
| Dead-stock accumulation | 100% | 0 | 72.49 |
| High freight | 100% | 0 | 187.39 |

Expiry, tight-budget, low-participation, forecast-error and regional-imbalance variants also ran; they were fully recorded in `scenarios/study.json`. Two replications yield exploratory estimates and wide uncertainty; they do not justify population claims. Low participation does not necessarily reduce fulfillment here because direct independent purchasing is retained as a fallback.

## Sensitivity experiment

The one-factor sweep varied participation (0/0.5), shop count (4/8), product count (2/3), freight (₹2/₹10 per km equivalent), sourcing radius (0.5/3 km), platform rate (0/15%), minimum margin (0/20%), supplier MOQ (15/45 packs), forecast multiplier (0.55/1.5), and vehicle capacity (12/35 packs). Two paired seeds and two days per condition were used. In this fixture, the 20% minimum margin condition had **60.79%** D fulfilment and **11 unfulfilled packs**, compared with 100% and 0 under the control. Several other variants remained fully fulfilled because opening stock and individual fallback masked the treatment. The full per-factor run and paired deltas are in `sensitivity/study.json`; no cross-factor interaction is inferred from this one-factor design.

## Scalability and stress

Complete D, one product, one day, seed 42, one replication, 0.20-second solver search ceiling:

| Shops | Candidate graph edges | D runtime seconds | Process peak RSS MB* | Fulfilment | Completed Phase 5 groups |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 25 | 0.733 | 238.4 | 100% | 1 |
| 20 | 100 | 0.525 | 244.4 | 93.24% | 0 |
| 50 | 625 | 1.238 | 263.5 | 93.16% | 0 |
| 100 | 2,500 | 2.026 | 279.6 | 93.24% | 0 |

\*RSS is the process high-water mark measured after each sequential case, so it is cumulative/non-decreasing and is **not** isolated per-case memory. At 20/50 shops diagnostics recorded bounded route/procurement rejections and re-optimization limits; at 100 shops allocation and procurement reported `UNKNOWN`. Demand fulfilment there includes individual fallback and does not mean the collective Phase 5 group completed. This is a useful detected scale/plan-feasibility limitation, not a success claim. The benchmark did not measure API latency or indexed PostGIS query latency; no such numbers are claimed.

## Reproduction

```powershell
python -m stockmesh.simulation.cli run .\data\phase8-paired --days 5 --seed 42 --replications 5 --ablations
python -m stockmesh.simulation.cli study scenarios .\data\phase8-scenarios --days 3 --seed 42 --replications 2 --search-seconds .2
python -m stockmesh.simulation.cli study sensitivity .\data\phase8-sensitivity --days 2 --seed 42 --replications 2 --search-seconds .2
python -m stockmesh.simulation.cli study stress .\data\phase8-stress --days 1 --seed 42 --replications 1 --search-seconds .2
```

Run with the project virtual environment and a clean output path. The CLI studies are deliberately explicit because scenario sweeps have real compute cost. Dashboard workers have stricter caps and do not run this full sweep. The reported measurements were generated before documentation rounding and are retained as JSON in the local ignored benchmark directory.
