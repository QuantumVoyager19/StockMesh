# StockMesh model evaluation report

## Latest run: fresh synthetic demo (2026-12-08)

The currently mounted XGBoost artifact was retrained after adding the
date-anchored demonstration data. Its training input spans 2026-01-01 through
2026-12-08 and contains 91,080 sales rows and 1,050 explicitly recorded
unmet-demand rows. All included input data is synthetic. The six fresh
shop-product series are the only series with observations in the later test
window; the older seeded shops have no observations after June.

The chronological validation cutoff is 2026-07-25 and the later test cutoff
is 2026-10-01. XGBoost was selected by 7-day validation MAE, not by the test
window:

| Method | 7-day validation MAE | 7-day test MAE | Test RMSE | Test WAPE | Test bias |
| --- | ---: | ---: | ---: | ---: | ---: |
| Moving average | 0.5651 | 0.6703 | 0.8704 | 0.1291 | 0.0378 |
| Random Forest | 0.5278 | 0.6591 | 0.8236 | 0.1270 | -0.0045 |
| XGBoost (selected) | **0.5201** | 0.6610 | 0.7984 | 0.1273 | 0.0285 |

The 7-day test metrics cover 42 product-day predictions (six products across
seven days). These synthetic metrics demonstrate the evaluation pipeline;
they are not evidence of real-retailer accuracy. Full horizon metrics and
training-data metadata are in `evaluation.json` and `metadata.json`.

The following baseline report is retained as a historical comparison; its
metrics do not describe the currently mounted model artifact.

## Run details

- Dataset: the deterministic synthetic demo fixture (10 shops, 500 shop
  products, 180 calendar days).
- Validation training rows: 53,500 leakage-safe product-day features.
- Validation cutoff: 2026-04-19; 30 recursive forecast dates per product.
- Test training rows: 71,500 leakage-safe product-day features.
- Test cutoff: 2026-05-25; 30 later recursive forecast dates per product.
- No future observed sales are fed into later predictions.
- Target: observed sales plus explicitly recorded unmet demand. This is a
  lower bound when merchants do not record every missed sale.
- Evaluated models: moving-average baseline, Random Forest, and XGBoost.
- Selection rule: lowest 7-day validation MAE.
- Selected artifact: XGBoost in native JSON format at
  `artifacts/models/xgboost.json`.

All metrics below are actual output from the local training run. MAE and RMSE
are in the synthetic product's inventory unit per daily prediction. WAPE and
bias are ratios (multiply by 100 for percentages); positive bias is
over-prediction, negative bias is under-prediction.

## Validation selection

The model was selected using the validation window's 7-day MAE. Lower is
better.

| Method | MAE | RMSE | WAPE | Bias |
| --- | ---: | ---: | ---: | ---: |
| Moving average | 0.8445 | 1.0822 | 0.3350 | 0.0679 |
| Random Forest | 0.7948 | 1.0107 | 0.3153 | 0.0502 |
| XGBoost | **0.7839** | **0.9924** | **0.3109** | 0.0396 |

## Test metrics

| Horizon | Method | MAE | RMSE | WAPE | Bias |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 day | Moving average | 0.8011 | 1.0393 | 0.3344 | 0.0363 |
| 1 day | Random Forest | 0.8106 | 1.0463 | 0.3383 | -0.0349 |
| 1 day | XGBoost | 0.7867 | 1.0096 | 0.3284 | -0.0371 |
| 7 days | Moving average | 0.8491 | 1.0991 | 0.3376 | 0.0095 |
| 7 days | Random Forest | 0.8187 | 1.0604 | 0.3255 | -0.0164 |
| 7 days | XGBoost | **0.7993** | **1.0411** | **0.3178** | -0.0238 |
| 14 days | Moving average | 0.8471 | 1.1015 | 0.3323 | -0.0013 |
| 14 days | Random Forest | 0.8277 | 1.0787 | 0.3247 | -0.0217 |
| 14 days | XGBoost | **0.8020** | **1.0487** | **0.3146** | -0.0336 |
| 30 days | Moving average | 0.8517 | 1.1143 | 0.3251 | -0.0261 |
| 30 days | Random Forest | 0.8531 | 1.1163 | 0.3257 | -0.0495 |
| 30 days | XGBoost | **0.8250** | **1.0827** | **0.3149** | -0.0619 |

Test prediction counts were 500, 3,500, 7,000, and 15,000 for the 1-, 7-, 14-,
and 30-day horizons respectively. The selected model's test demand-spike MAE
was 1.2766, 1.2956, 1.2284, and 1.2560 for those horizons. Spike membership is
defined relative to the product's recent prior 7-day average.

## Artifacts

The training run saved:

- `artifacts/models/evaluation.json` — validation and test predictions and
  metrics.
- `artifacts/models/metadata.json` — selected model, feature list, training
  timestamp, validation/test cutoffs and metrics, and synthetic-data warning.
- `artifacts/models/xgboost.json` — selected XGBoost model.
- `artifacts/models/model_comparison.png` — MAE by horizon.
- `artifacts/models/actual_vs_predicted.png` — one example product.
- `artifacts/models/per_group_metrics.csv` — metrics by shop and canonical
  product.
- `artifacts/models/feature_importance.csv` — fitted model feature
  importances.

## Interpretation and limitations

XGBoost had the lowest 7-day MAE on the synthetic validation window, so it was
selected for this run. Its test-window metrics are reported separately and
were not used for model selection. This does not imply it will outperform on
real retailer data.
The evaluation uses synthetic demand patterns and a synthetic latent-demand
reference that is kept separate; the latent reference was not used as the model
target. The models learn only from observed synthetic sales plus explicitly
recorded unmet demand.

There is one validation window and one later test window, not a multi-season
production validation. Merchant stockout reporting may be incomplete, the
safety-stock assumptions are simplified, and cross-shop transferability still
depends on compatible units. Retrain and evaluate with representative,
consented retailer data before using this model for operational decisions.
