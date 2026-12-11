# StockMesh business analytics data completeness audit

## Baseline · December 11, 2026

I requested the full authenticated analytics report for each of the 24 existing shops for November 12–December 11, inclusive in UTC. The demo had 24 shops and accounts, 50 canonical products, 187 shop-product rows, 33,660 sales, 344 unmet-demand events, one completed execution group, and one cancelled group. The inventory movement ledger had no `waste` entries. The baseline responses are in `build/analytics-audit/before.json`.

Shop 1 returned one participating business, ₹15,278 catalogue-valued stock, 100% current reconciled forecast coverage, and zero recorded waste events. It had no qualifying receiving or completed supplying line. Only shops 23 and 24 showed a completed transfer. Shop 24 had ₹2.51 in projected route savings. The original seller branch incorrectly required shop 23 to be both seller and buyer to see its own settled product proceeds. The original execution group also had a final approval nine seconds before creation, which caused a negative average approval time.

## Fixes and generated history

- Finance now reports a supplying shop's own product proceeds on completed, fully settled lines. It still omits the receiving shop's freight, fees, payment totals and obligations from the seller's shipment record.
- Approval timing excludes impossible negative intervals and marks coverage partial when a recorded approval has invalid timing. Approval and completion counts still use the preserved state records. The historical timestamp was left intact.
- The replay exposed a PostgreSQL error in the normal inventory-sale workflow. A daily sale inserted integer `0` into a Boolean provenance column. The service now writes a typed Boolean. The trusted replay can provide a dated synthetic sale; regular merchant requests retain their existing sale date and provenance behavior. A synthetic sale appended to a merchant day cannot change that day into a fully synthetic observation.
- The fixture added 72 shelf-restock and customer follow-up cycles across all 24 shops, from October 4 through November 29. Each partially filled request records one pack fulfilled out of two at the time. The remaining pack is sold the following day, with the request/sale reference in its stock movement note. The historical sales row count stays constant because daily sales aggregate by SKU and date. The demand report still measures fulfilment **at the observed request**, so the later sale does not rewrite that original ratio.
- The execution service produced eight extra groups: two completed historical transfers, one cancelled transfer that released its reservation, two completed collective supplier purchases, one delivered individual supplier purchase with a partial payment, one completed individual supplier purchase, and one current transfer awaiting approval. The current proposal has the usual approval deadline and claims no reserved stock. The completed cases used actual approvals, reservation, scheduling, dispatch, verified receipt and the settlement ledger. Fictional supplier quotes, tiers, vehicle terms and route plans are saved in each proposal's version snapshot.
- Historical execution replay reads only sales and unmet observations available before its issue day. Dated test stocks are reconstructed from recorded movements for the participating SKUs, and explicitly labelled opening/closing counts preserve the baseline retail ledger. The script verifies that transfers conserve stock and that only accepted external procurement adds stock within the execution cycle. Replayed seven-day moving-average forecasts are distinctly synthetic historical comparisons. Current 7-, 14- and 30-day snapshots were refreshed through the existing application service with the saved XGBoost model.

| PostgreSQL evidence | Before | After |
|---|---:|---:|
| Shops / shop login accounts | 24 / 24 | 24 / 24 |
| Canonical products / shop-product combinations | 50 / 187 | 50 / 187 |
| Daily sales rows | 33,660 | 33,660 |
| Recorded unmet events | 344 | 416 |
| Inventory movement rows | 33,186 | 33,412 |
| Waste movements | 0 | 42 |
| Purchase orders | 3,417 | 3,423 |
| Execution groups / shipment lines | 2 / 4 | 10 / 14 |
| Completed / cancelled execution groups | 1 / 1 | 6 / 2 |
| Delivered with balance / awaiting approval | 0 / 0 | 1 / 1 |
| Finance ledger postings | 8 | 40 |
| Persisted forecast rows | 561 | 1,309 |

All 42 generated waste movements removed one pack. Valuing those packs at the catalogue procurement costs gives **₹5,078.00** across the full seeded span. This is a replacement-cost estimate. The stock audit found zero negative chronological balances, zero chronological over-reservations, zero current stock/reservation discrepancies, and zero duplicate completion events. Repeating the same seed command added no events or transactions.

## Verified analytics for November 12–December 11

| Section | Authorized network result | Basis and scope |
|---|---|---|
| Overview | 24 businesses, 2 completed transfer groups, 100% fresh forecast coverage | The shop view counts its own business. The overview reuses totals from the other sections. |
| Financial | ₹13,16,350.00 recorded retail sales, ₹1,544.00 internal transfer product value, ₹2,502.00 external supplier product spend, ₹12.56 freight and ₹15.89 fees. ₹4,074.45 total obligations, ₹3,779.48 settled, ₹294.97 outstanding. | SQL confirmed the ledger and retail sums. Product, freight and fee postings form obligations. The transfer amount is a single internal flow. A seller sees its own proceeds, and a receiving shop sees its own charges and payments. |
| Inventory | ₹2,51,606.00 on-hand valuation, 14 waste movements, 14 packs wasted, catalogue replacement-cost estimate ₹1,733.00 | SQL confirmed on-hand quantity × catalogue procurement cost and the waste proxy. Shop/SKU filters apply. Current balances and latest forecasts use report time. Movement rates and turnover use dated ledger rows. |
| Demand | 29 explicitly recorded out-of-stock events. All 24 shops have a generated partial request for a product they carry in the reporting window and scored seven-day forecast examples. | Fulfilment uses fulfilled ÷ requested at observation time. The synthetic follow-up sale is a later sale. Error metrics use pre-outcome, fresh saved forecasts with complete daily outcome windows. |
| Procurement | ₹1,339.55 independent quotes versus ₹1,336.95 collective scenario, ₹2.60 projected savings | Equal-service frozen quote snapshots support the comparison. Supplier receipts and charges come from recorded delivery and ledger entries. The buyer sees its allocation. |
| Logistics | 6 planned routes, 2 consolidated trips, 7 fully accepted shipments, 100% on time. ₹20.11 projected independent cost versus ₹16.06 projected consolidated cost, a ₹4.05 difference. | Whole-route quantities and distance are limited to the network scope. Shop cost comparisons use their eligible allocations. Verified handover times and posted freight are recorded. |
| Transactions | 8 created groups, 6 fully approved, 4 completed in the period, 2 cancelled created-cohort groups, and 1 group owing payment. Five approvals had usable timing, averaging 1 second. | Counts distinguish proposal cohorts, dated events and individual shipment lines. Status filters select the current group state. Balance is calculated as of period end. |
| Sustainability | 14 waste movements with no measured emissions or avoided-waste estimate | A single equal-service transaction with a sourced distance baseline is required for a distance comparison. A sourced emissions factor is also required for emissions. |
| Recommendations | 50 recommendations on the first network page. Shop 1 has 6, including a recurring unmet-demand investigation and forecast-shortage reviews. | Advice comes from current stock and forecast evidence, repeated dated unmet events, and qualifying procurement and route comparisons. Shop access applies before generating advice. |

Settled seller product proceeds are ₹384.00 for shop 1 and ₹1,160.00 for shop 23. Catalogue cost proxies put seller gross estimates at ₹36.00 and ₹80.00, respectively. Actual seller and buyer margin requires lot-level acquisition cost and downstream sales linked to received stock. Some stock-turnover or waste-rate values are unavailable where their denominator lacks movement or sales evidence. Other expected gaps include absent procurement or receiving activity, unavailable comparison periods, missing batch and expiry dates, stockout duration, missing GPS observations, and supplier- or environment-specific measures without qualifying source data. The waste events represent synthetic spoilage/write-offs. The application has no batch-expiry evidence for these movements.

## Three-shop walkthrough

Open [Business Analytics](http://localhost:8003/dashboard/analytics) after signing in. Set **From** to **2026-11-12**, **Through** to **2026-12-11**, and **Forecast horizon** to **7 days**. Use **Refresh report** if needed. Sign out before switching shops. Clear filters between steps unless the step specifies them.

1. **Shop 1, `shop1`**. Open **Financial** and find ₹384.00 settled transfer proceeds, ₹36.00 estimated seller gross, ₹294.97 paid and ₹294.97 outstanding on the receiving side. In **Transactions**, enter **Product ID 1002**, choose **Transfer** and **completed**, and find 12 accepted packs for the November 19 transfer. Clear filters. In **Inventory**, find one waste movement. In **Demand**, enter **Product ID 1002** and find 50% recorded fulfilment, one unmet pack and a seven-day mean absolute forecast error of five packs. The next-day sale demonstrates follow-up, and an observed waste event alone cannot establish waste reduction.
2. **Shop 9, `shop9`**. Open **Financial** and confirm ₹979.59 settled with ₹0 outstanding. In **Transactions**, apply **1002 / Transfer / completed** and find 12 received packs. Clear filters. In **Procurement**, find 12 received packs of product 1003 and ₹1.30 in projected procurement savings. In **Logistics**, find its ₹0.17 share of projected route savings and 100% on-time delivery across two verified shipments.
3. **Shop 13, `shop13`**. In **Transactions**, choose **Transfer** and **cancelled** to see the releases, including the November 13 generated case. Clear filters. Open **Procurement** and compare 24 received packs of product 1003 across collective and individual purchases, with ₹1.30 projected collective savings. In **Logistics**, find ₹1.37 in projected route savings. In **Financial**, see ₹1,179.65 settled with no outstanding balance. In **Inventory**, zero waste movements is a valid result for this reporting period.

All observed operational and financial figures above describe the synthetic demo. Simulated confirmations, frozen quote comparisons and current cost proxies have different evidence and are labelled accordingly.

The optional admin-only sustainability scenario also worked on the November 24 collective order. Two equal-service depot–supplier–shop–depot trips totalled 6,039 m from the frozen coordinates using Haversine distance, rounded up per leg. The saved consolidated route was 4,630 m, producing an estimated difference of 1,409 m. A fictional input of 180 g CO₂e/km produced 253.62 g CO₂e for that scenario. The API denied the same request without admin authentication. Ordinary reports leave the comparison unavailable when no inputs are supplied.

## Verification

- Focused analytics and inventory checks finished with **15 passed**, including a native PostgreSQL sale and ledger/report reconciliation.
- The full regression suite finished with **224 passed, 4 skipped**. Three optional Chromium checks require an executable configured in the Linux test runner. The spatial test verified the PostgreSQL Haversine fallback before skipping its unavailable PostGIS extension check.
- Live API checks passed for all **24 shop reports** and **nine network endpoints**. The report verifier checked product, transaction type, status, date and 7-, 14- and 30-day forecast horizons. It rejected an unsupported horizon and verified an equal-length previous-period comparison on a closed reporting window. Shop 1's session could read its report, received **403** for shop 9 and **401** for the network endpoint. The verifier logged out.
- A separate live Edge run signed in as shop 1, rendered all **nine tabs**, matched the displayed ₹294.97 to the API, exercised date, product, transaction status/type, horizon and comparison controls, then logged out. The authorized network scenario and its default unavailable case were checked through the API.
- The original stock identities, credentials and database volume remain in use. The API was restarted to load the code fixes. The demo remains available on port 8003.

## Reproduce in the existing demo

Keep Docker Desktop and the dated hackathon stack running. Run this from PowerShell in the project directory. Use the installed Docker executable path if it is absent from `PATH`.

```powershell
$docker = Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\resources\bin\docker.exe'
& $docker exec stockmesh-hackathon-api-1 python /workspace/scripts/seed_analytics_history.py --as-of 2026-12-11 --refresh
.\.venv\Scripts\python.exe scripts\verify_analytics_history.py --demo-volume-date 2026-12-10
```

The as-of date anchors the synthetic **history**. The separate December 10 date identifies the populated demo volume and its credential directory. The script rejects other databases and avoids appending a second dated version to the same demo volume. Repeating with the same anchor leaves the ledger unchanged and can refresh current forecast coverage. The seed script writes no passwords or account records. The verifier reads the credentials locally and keeps them out of its JSON evidence.

## Metric inventory across all 24 shops

Baseline and refreshed counts show **zero / unavailable / emitted cards**. Product-level metrics can emit multiple cards for a shop. An omitted card has no eligible product record or is outside shop visibility. A numeric zero is a valid measured result under the stated calculation. Unavailable means the source, denominator, scope or eligibility in the reason column prevented a calculation. The tables include network-only indicators when present.

The dashboard uses inclusive UTC dates. ?Current? indicates report-generation stock, forecast freshness or current metadata. Transaction cohorts use creation dates and current-version approvals by period end. Events use their recorded UTC time. Execution and finance source/destination visibility applies before aggregation. Owner-only financial details and network-only comparisons follow the scope rules above.

### Overview
| Metric | Sources | Date basis | Calculation or eligibility | Shop cards before → after | Unavailable or limited evidence |
|---|---|---|---|---|---|
| Participating businesses | `shops` | Current | Businesses in scope; product/category filters restrict the count to matching shop products. | 0 / 0 / 24 → 0 / 0 / 24 | — |
| Product proceeds on settled transfers | `execution_finance` | Selected period | Transfer product charges for completed, fully settled lines without refunds or credits. | 0 / 24 / 24 → 0 / 22 / 24 | No qualifying supporting records |
| Completed transfer-containing groups | `execution_transactions`, `execution_events` | Selected period | Completed transaction groups with an in-scope peer transfer. Each group is counted once. | 22 / 0 / 24 → 20 / 0 / 24 | — |
| Fulfilment of recorded unmet-event requests | `unmet_demand` | Selected period | Fulfilled ÷ requested within recorded unmet-demand events. Fully served sales are outside this cohort. | 18 / 137 / 187 → 16 / 117 / 187 | No recorded requested quantities |
| Fresh reconciled forecast coverage | `geo_analytics` | Current | Fresh snapshots at the selected horizon matching current inventory and movement version. | 0 / 0 / 24 → 0 / 0 / 24 | — |
| Estimated consolidation savings | `execution_versions` | Selected period | Independent estimates minus allocated route expense on matched shipments. | 0 / 23 / 24 → 1 / 20 / 24 | No qualifying supporting records |
| Outstanding obligations | `execution_finance` | Selected period | Through period end: total per-line positive balances after net payments. | 3 / 21 / 24 → 3 / 20 / 24 | No receiving shipment lines qualify for this report Settlement and freight details require the receiving shop scope |
| Estimated procurement savings | `execution_versions` | Selected period | Frozen Phase 3 whole-basket comparison. Uses equivalent fulfilled quantities and quoted delivery terms. | 1 / 23 / 24 → 1 / 21 / 24 | No qualifying supporting records |
| Successfully redistributed surplus | `execution_events` | Selected period | Sum of accepted peer-transfer quantities by verified delivery date. | 0 / 0 / 2 → 0 / 0 / 4 | — |
| Current inventory valuation | `inventory`, `shop_products` | Current | On-hand × current catalogue procurement price, rounded to paise per product. Replacement-cost proxy. | 0 / 0 / 24 → 0 / 0 / 24 | — |
| Recorded inventory wastage | `inventory_movements` | Selected period | Negative inventory movements recorded as waste during the period. | 187 / 0 / 187 → 173 / 0 / 187 | — |
| Recorded waste movements | `inventory_movements` | Selected period | Count of waste movements within the date window. | 24 / 0 / 24 → 10 / 0 / 24 | — |

### Finance
| Metric | Sources | Date basis | Calculation or eligibility | Shop cards before → after | Unavailable or limited evidence |
|---|---|---|---|---|---|
| Approved face value of proposal terms | `execution_lines` | Selected period | Frozen full product, freight and fees for qualifying proposals created in the period; excludes voided lines. | 22 / 0 / 24 → 19 / 0 / 24 | — |
| B2B transfer value | `execution_finance` | Selected period | Posted transfer-product debits during the window. Counted once per shipment line. | 22 / 0 / 24 → 20 / 0 / 24 | — |
| Projected buyer retail margin | `execution_versions` | Selected period | Mean frozen receiving margin per proposed transfer line. | 0 / 23 / 24 → 0 / 21 / 24 | No qualifying supporting records |
| Stock purchased from peers | `execution_finance` | Selected period | Period product amounts for lines where the shop is the receiver. | 23 / 0 / 24 → 22 / 0 / 24 | — |
| Product proceeds on settled transfers | `execution_finance` | Selected period | Transfer product charges for completed, fully settled lines without refunds or credits. | 0 / 24 / 24 → 0 / 22 / 24 | No qualifying supporting records |
| Completed supplying-shop transfer revenue | `execution_finance` | Selected period | Gross product charges on transfer groups completed in the window. Internal redistribution value at network scope. | 23 / 0 / 24 → 22 / 0 / 24 | — |
| Credits and adjustments | `execution_finance` | Selected period | Credits posted within the period; credited amounts are not attributed to individual charge types. | 3 / 21 / 24 → 4 / 20 / 24 | No receiving shipment lines qualify for this report Settlement and freight details require the receiving shop scope |
| Posted transportation expenses | `execution_finance` | Selected period | Phase 5 freight posted at dispatch. The ledger records the agreed allocation. | 2 / 21 / 24 → 0 / 20 / 24 | No receiving shipment lines qualify for this report Settlement and freight details require the receiving shop scope |
| Posted payment obligations | `execution_finance` | Selected period | Through period end: product + freight + platform − credits. | 2 / 21 / 24 → 0 / 20 / 24 | No receiving shipment lines qualify for this report Settlement and freight details require the receiving shop scope |
| Outstanding obligations | `execution_finance` | Selected period | Through period end: total per-line positive balances after net payments. | 3 / 21 / 24 → 3 / 20 / 24 | No receiving shipment lines qualify for this report Settlement and freight details require the receiving shop scope |
| Posted platform fees | `execution_finance` | Selected period | Period platform charges accrued on accepted stock. | 2 / 21 / 24 → 0 / 20 / 24 | No receiving shipment lines qualify for this report Settlement and freight details require the receiving shop scope |
| Posted external procurement product cost | `execution_finance` | Selected period | Period procurement product charges. Each receipt is counted once. | 23 / 0 / 24 → 20 / 0 / 24 | — |
| Realized retail margin on redistributed stock | `historical_sales`, `execution_finance` | Selected period | Requires retail sale-to-receipt matching and acquisition costs. | 0 / 24 / 24 → 0 / 24 / 24 | Sales records contain no receipt or lot reference |
| Realized supplying margin at acquisition cost | `execution_finance`, `inventory_movements` | Selected period | An attributable lot acquisition cost is required. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Refunds recorded | `execution_finance` | Selected period | Refunds posted within the period; part of the net payments calculation. | 3 / 21 / 24 → 4 / 20 / 24 | No receiving shipment lines qualify for this report Settlement and freight details require the receiving shop scope |
| Refunds due | `execution_finance` | Selected period | Through period end: total per-line overpayments after credits. | 3 / 21 / 24 → 4 / 20 / 24 | No receiving shipment lines qualify for this report Settlement and freight details require the receiving shop scope |
| Recorded retail sales | `historical_sales` | Selected period | Sum of recorded sales amounts. Product cost and downstream attribution are separate. | 0 / 0 / 24 → 0 / 0 / 24 | — |
| Supplying gross margin amount at catalogue cost | `execution_finance`, `execution_versions` | Selected period | Gross transfer product charge less accepted quantity × frozen catalogue cost. | 0 / 23 / 24 → 0 / 22 / 24 | No qualifying supporting records |
| Net payments recorded | `execution_finance` | Selected period | Payments minus refunds posted within the period. Phase 5 payment confirmations are simulated. | 2 / 21 / 24 → 0 / 20 / 24 | No receiving shipment lines qualify for this report Settlement and freight details require the receiving shop scope |

### Inventory
| Metric | Sources | Date basis | Calculation or eligibility | Shop cards before → after | Unavailable or limited evidence |
|---|---|---|---|---|---|
| Available stock | `inventory` | Current | On-hand stock minus reservations. | 6 / 0 / 187 → 4 / 0 / 187 | — |
| Physical stock age | `inventory_movements` | Current | Requires receipt-to-current-stock attribution. | 0 / 24 / 24 → 0 / 24 / 24 | Sale inactivity is available; physical lot age is unavailable |
| Capital in slow and dead stock | `inventory`, `historical_sales` | Current | Current catalogue valuation of classified slow or dead on-hand stock. | 24 / 0 / 24 → 24 / 0 / 24 | — |
| Expiry-sensitive inventory | `inventory` | Current | Requires dated lots for on-hand inventory. | 0 / 24 / 24 → 0 / 24 / 24 | Inventory has no reliable dated lot balances |
| Fresh reconciled forecast coverage | `geo_analytics` | Current | Fresh snapshots at the selected horizon matching current inventory and movement version. | 0 / 0 / 24 → 0 / 0 / 24 | — |
| Confirmed incoming commitments | `incoming_purchases` | Current | Confirmed unreceived purchase quantities. May overlap stock in transit. | 0 / 0 / 59 → 0 / 0 / 59 | — |
| Period stock turnover by value | `inventory_movements`, `shop_products` | Selected period | Sale movements ÷ average opening and closing stock, both weighted at current catalogue cost. Reconciled ledger only. | 0 / 2 / 24 → 0 / 2 / 24 | No qualifying supporting records |
| On-hand quantity | `inventory` | Current | Sum within the same canonical product and standardized unit. | 6 / 0 / 187 → 4 / 0 / 187 | — |
| Reserved stock | `inventory` | Current | Sum within the same canonical product and standardized unit. | 163 / 0 / 187 → 163 / 0 / 187 | — |
| Predicted shortage | `geo_analytics` | Current | Sum within the same canonical product and standardized unit. | 91 / 0 / 187 → 84 / 0 / 187 | — |
| Transferable surplus | `geo_analytics` | Current | Sum within the same canonical product and standardized unit. | 108 / 0 / 187 → 114 / 0 / 187 | — |
| Current inventory valuation | `inventory`, `shop_products` | Current | On-hand × current catalogue procurement price, rounded to paise per product. Replacement-cost proxy. | 0 / 0 / 24 → 0 / 0 / 24 | — |
| Mean product wastage rate | `inventory_movements` | Selected period | Mean shop-product ratio of waste ÷ (opening stock + positive movements). Reconciled ledger only. | 22 / 2 / 24 → 8 / 2 / 24 | No qualifying supporting records |
| Recorded inventory wastage | `inventory_movements` | Selected period | Negative inventory movements recorded as waste during the period. | 187 / 0 / 187 → 173 / 0 / 187 | — |
| Recorded waste movements | `inventory_movements` | Selected period | Count of waste movements within the date window. | 24 / 0 / 24 → 10 / 0 / 24 | — |

### Demand
| Metric | Sources | Date basis | Calculation or eligibility | Shop cards before → after | Unavailable or limited evidence |
|---|---|---|---|---|---|
| Fulfilment of recorded unmet-event requests | `unmet_demand` | Selected period | Fulfilled ÷ requested within recorded unmet-demand events. Fully served sales are outside this cohort. | 18 / 137 / 187 → 16 / 117 / 187 | No recorded requested quantities |
| Signed forecast bias | `forecasts`, `historical_sales`, `unmet_demand` | Selected period | Forecast issued by window start versus complete daily sales plus expressly recorded unmet demand. Overlapping windows may reuse outcome days. | 0 / 187 / 187 → 8 / 0 / 187 | No complete leakage-eligible windows or the observed denominator is zero |
| Mean absolute error | `forecasts`, `historical_sales`, `unmet_demand` | Selected period | Forecast issued by window start versus complete daily sales plus expressly recorded unmet demand. Overlapping windows may reuse outcome days. | 0 / 187 / 187 → 3 / 0 / 187 | No complete leakage-eligible windows or the observed denominator is zero |
| Root mean squared error | `forecasts`, `historical_sales`, `unmet_demand` | Selected period | Forecast issued by window start versus complete daily sales plus expressly recorded unmet demand. Overlapping windows may reuse outcome days. | 0 / 187 / 187 → 3 / 0 / 187 | No complete leakage-eligible windows or the observed denominator is zero |
| Weighted absolute percentage error | `forecasts`, `historical_sales`, `unmet_demand` | Selected period | Forecast issued by window start versus complete daily sales plus expressly recorded unmet demand. Overlapping windows may reuse outcome days. | 0 / 187 / 187 → 3 / 0 / 187 | No complete leakage-eligible windows or the observed denominator is zero |
| Recorded retail sales | `historical_sales` | Selected period | Sum of recorded sales amounts. Product cost and downstream attribution are separate. | 0 / 0 / 24 → 0 / 0 / 24 | — |
| Observed stockout duration | `unmet_demand` | Selected period | Duration requires a verified start and replenishment interval. | 0 / 24 / 24 → 0 / 24 / 24 | Point-in-time unmet observations do not measure how long a shelf was empty |
| Recorded out-of-stock events | `unmet_demand` | Selected period | Count of events explicitly marked out_of_stock in the selected product records. | 9 / 0 / 24 → 9 / 0 / 24 | — |
| Recorded unmet demand | `unmet_demand` | Selected period | Sum of recorded unmet quantity. | 0 / 137 / 187 → 0 / 117 / 187 | No qualifying supporting records |

### Procurement
| Metric | Sources | Date basis | Calculation or eligibility | Shop cards before → after | Unavailable or limited evidence |
|---|---|---|---|---|---|
| Supplier purchases confirmed locally | `execution_events`, `execution_versions` | Selected period | Product and standardized unit held constant. | 0 / 0 / 1 → 0 / 0 / 4 | — |
| Comparable collective procurement cost | `execution_versions` | Selected period | Frozen Phase 3 whole-basket comparison. Uses equivalent fulfilled quantities and quoted delivery terms. | 0 / 23 / 24 → 0 / 21 / 24 | No qualifying supporting records |
| Quotation-linked lines past validity | `execution_versions` | Selected period | Created-cohort procurement lines whose frozen quotation validity ended before period end. | 24 / 0 / 24 → 21 / 0 / 24 | — |
| Supplier quantity accepted in period | `execution_events`, `execution_versions` | Selected period | Product and standardized unit held constant. | 0 / 0 / 1 → 0 / 0 / 4 | — |
| Comparable independent procurement cost | `execution_versions` | Selected period | Frozen Phase 3 whole-basket comparison. Uses equivalent fulfilled quantities and quoted delivery terms. | 0 / 23 / 24 → 0 / 21 / 24 | No qualifying supporting records |
| Estimated procurement savings | `execution_versions` | Selected period | Frozen Phase 3 whole-basket comparison. Uses equivalent fulfilled quantities and quoted delivery terms. | 1 / 23 / 24 → 1 / 21 / 24 | No qualifying supporting records |
| Proposed supplier purchases | `execution_events`, `execution_versions` | Selected period | Product and standardized unit held constant. | 0 / 0 / 1 → 0 / 0 / 4 | — |
| Realized procurement savings | `execution_finance` | Selected period | Requires a contemporaneous comparable actual alternative and verified external settlement. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Requirement after proposed redistribution | `execution_events`, `execution_versions` | Selected period | Product and standardized unit held constant. | 0 / 0 / 3 → 0 / 0 / 29 | — |
| Supplier-caused cancellation rate | `execution_lines` | Selected period | Requires a durable supplier-attributed cancellation reason. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Supplier fulfilment by due product | `execution_lines`, `execution_events` | Selected period | Accepted pack ÷ ordered pack for due, locally confirmed lines created in the period. | 0 / 0 / 1 → 0 / 0 / 4 | — |
| Mean verified supplier lead time | `execution_events` | Selected period | Local confirmation to complete acceptance of procurement shipments. | 0 / 23 / 24 → 0 / 20 / 24 | No qualifying supporting records |
| Projected remaining requirement | `execution_events`, `execution_versions` | Selected period | Product and standardized unit held constant. | 0 / 0 / 3 → 0 / 0 / 29 | — |
| Voided proposal-line rate | `execution_lines` | Selected period | Voided lines ÷ procurement lines in created-window proposals. Includes buyer-side cancellation. | 1 / 23 / 24 → 4 / 20 / 24 | No qualifying supporting records |

### Logistics
| Metric | Sources | Date basis | Calculation or eligibility | Shop cards before → after | Unavailable or limited evidence |
|---|---|---|---|---|---|
| Completed shipments | `execution_events` | Selected period | Distinct shipment lines reaching full verified acceptance during the window. | 22 / 0 / 24 → 19 / 0 / 24 | — |
| Planned consolidated trips | `execution_versions` | Selected period | Complete admin-visible routes with two or more assigned shipments. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Freight per dispatched unit | `execution_finance` | Selected period | Posted freight ÷ dispatched quantity of the same product. | 0 / 0 / 1 → 0 / 0 / 5 | — |
| Due shipment incomplete rate | `execution_events` | Selected period | Incomplete dispatched shipments ÷ dispatched shipments with a deadline within the window. | 2 / 22 / 24 → 5 / 19 / 24 | No qualifying supporting records |
| Comparable consolidated cost | `execution_versions` | Selected period | Phase 4 allocated charges on the same comparable shipment lines. | 0 / 23 / 24 → 0 / 20 / 24 | No qualifying supporting records |
| Estimated route distance | `execution_versions` | Selected period | Sum of stored route lengths for fully in-scope route plans, once per route. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Estimated route duration | `execution_versions` | Selected period | Sum of planned route elapsed durations. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Comparable independent delivery cost | `execution_versions` | Selected period | Sum of Phase 4 comparable independent costs on priced shipment lines. | 0 / 23 / 24 → 0 / 20 / 24 | No qualifying supporting records |
| Estimated consolidation savings | `execution_versions` | Selected period | Independent estimates minus allocated route expense on matched shipments. | 0 / 23 / 24 → 1 / 20 / 24 | No qualifying supporting records |
| On-time full delivery rate | `execution_events` | Selected period | Fully accepted by the approved deadline ÷ fully accepted lines with a known deadline. | 0 / 22 / 24 → 0 / 19 / 24 | No qualifying supporting records |
| Routes assigned to visible proposal lines | `execution_versions` | Selected period | Distinct transaction and route IDs from non-voided lines created in the period. | 22 / 0 / 24 → 18 / 0 / 24 | — |
| Realized consolidation savings | `execution_finance` | Selected period | A verified actual-cost counterfactual is required. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Mean planned vehicle weight utilization | `execution_versions` | Selected period | Average of peak planned weight ÷ vehicle weight capacity. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Actual tracked journey distance | `execution_events` | Selected period | Requires trip odometer or telematics records; verified handovers record timestamps only. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Posted transportation expenses | `execution_finance` | Selected period | Freight posted at dispatch for each authorized paying line. | 0 / 23 / 24 → 0 / 20 / 24 | No qualifying supporting records |
| Unscheduled optimization shipments | `execution_versions` | Selected period | Execution retains accepted, fully routed plans. Unexecuted optimizer outputs are not durably archived. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Mean verified dispatch-to-delivery duration | `execution_events` | Selected period | Elapsed seconds from dispatch to full acceptance. | 0 / 22 / 24 → 0 / 19 / 24 | No qualifying supporting records |

### Transactions
| Metric | Sources | Date basis | Calculation or eligibility | Shop cards before → after | Unavailable or limited evidence |
|---|---|---|---|---|---|
| Mean approval hours | `execution_approvals` | Selected period | Hours from proposal creation to its final current-version approval. Excludes approvals dated before creation. | 0 / 22 / 24 → 0 / 20 / 24 | No approved proposal with a valid creation-to-approval timeline. No qualifying supporting records |
| Proposals fully approved | `execution_transactions`, `execution_events` | Selected period | Created-window cohort approved by every participant on its current version by period end. | 22 / 0 / 24 → 18 / 0 / 24 | — |
| Cancelled created-cohort groups | `execution_transactions`, `execution_events` | Selected period | Current state of distinct groups created during the selected window. | 20 / 0 / 24 → 20 / 0 / 24 | — |
| Created-cohort groups completed | `execution_transactions`, `execution_events` | Selected period | Created-window groups completed by period end. | 22 / 0 / 24 → 19 / 0 / 24 | — |
| Created-cohort groups dispatched | `execution_transactions`, `execution_events` | Selected period | Created-window groups with at least one dispatch by period end. | 22 / 0 / 24 → 19 / 0 / 24 | — |
| Transactions completed in the period | `execution_transactions`, `execution_events` | Selected period | Distinct completion events, including older proposals. | 22 / 0 / 24 → 19 / 0 / 24 | — |
| Fully accepted shipments | `execution_transactions`, `execution_events` | Selected period | Shipments reaching complete, verified acceptance in this period. | 22 / 0 / 24 → 19 / 0 / 24 | — |
| Completed transfer-containing groups | `execution_transactions`, `execution_events` | Selected period | Completed transaction groups with an in-scope peer transfer. Each group is counted once. | 22 / 0 / 24 → 20 / 0 / 24 | — |
| Created-cohort completion rate | `execution_events` | Selected period | Created-window groups completed by period end ÷ groups created in the same window. | 4 / 18 / 24 → 1 / 18 / 24 | No qualifying supporting records |
| Mean verified delivery hours | `execution_events` | Selected period | Dispatch to complete acceptance. Includes fully accepted shipments only. | 0 / 22 / 24 → 0 / 19 / 24 | No qualifying supporting records |
| Shipment lines dispatched | `execution_transactions`, `execution_events` | Selected period | Distinct dispatches within the period. | 22 / 0 / 24 → 19 / 0 / 24 | — |
| Disputed created-cohort groups | `execution_transactions`, `execution_events` | Selected period | Current state of distinct groups created during the selected window. | 24 / 0 / 24 → 24 / 0 / 24 | — |
| Expired created-cohort groups | `execution_transactions`, `execution_events` | Selected period | Current state of distinct groups created during the selected window. | 24 / 0 / 24 → 24 / 0 / 24 | — |
| Groups with outstanding settlements | `execution_transactions`, `execution_events` | Selected period | Groups with any positive outstanding balance on a buyer-visible line as of period end. | 24 / 0 / 24 → 23 / 0 / 24 | — |
| Partially accepted lines | `execution_transactions`, `execution_events` | Selected period | Lines with acceptance in the period that remain partial as of period end. | 24 / 0 / 24 → 24 / 0 / 24 | — |
| Proposals created | `execution_transactions`, `execution_events` | Selected period | Distinct transaction groups created within the period. | 18 / 0 / 24 → 18 / 0 / 24 | — |
| Successfully redistributed surplus | `execution_events` | Selected period | Sum of accepted peer-transfer quantities by verified delivery date. | 0 / 0 / 2 → 0 / 0 / 4 | — |
| Rejected created-cohort groups | `execution_transactions`, `execution_events` | Selected period | Current state of distinct groups created during the selected window. | 24 / 0 / 24 → 24 / 0 / 24 | — |
| Returned created-cohort groups | `execution_transactions`, `execution_events` | Selected period | Current state of distinct groups created during the selected window. | 24 / 0 / 24 → 24 / 0 / 24 | — |
| Groups scheduled in the period | `execution_transactions`, `execution_events` | Selected period | Distinct transactions with a scheduling event. | 22 / 0 / 24 → 19 / 0 / 24 | — |

### Sustainability
| Metric | Sources | Date basis | Calculation or eligibility | Shop cards before → after | Unavailable or limited evidence |
|---|---|---|---|---|---|
| Estimated avoided procurement | `execution_versions` | Selected period | Requires a verified otherwise-equivalent purchase counterfactual. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Estimated avoided wastage | `inventory_movements` | Selected period | Requires a credible no-redistribution wastage counterfactual. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Estimated transport emissions difference | `execution_versions` | Selected period | Estimated distance difference in km × supplied g CO2e/km; assumes comparable vehicles and loads. No uncertainty interval is available. | 0 / 24 / 24 → 0 / 24 / 24 | Requires a comparable distance and sourced emissions factor |
| Estimated reduction in route distance | `execution_versions` | Selected period | Supplied equal-service independent distance minus the entire saved consolidated distance. | 0 / 24 / 24 → 0 / 24 / 24 | Provide a sourced, equal-service distance for one complete, unfiltered proposal group |
| Expiry-sensitive stock redistributed | `execution_events` | Selected period | Requires verified lot expiry matched to accepted units. | 0 / 24 / 24 → 0 / 24 / 24 | No qualifying supporting records |
| Successfully redistributed surplus | `execution_events` | Selected period | Sum of accepted peer-transfer quantities by verified delivery date. | 0 / 0 / 2 → 0 / 0 / 4 | — |
| Recorded inventory wastage | `inventory_movements` | Selected period | Negative inventory movements recorded as waste during the period. | 187 / 0 / 187 → 173 / 0 / 187 | — |
| Recorded waste movements | `inventory_movements` | Selected period | Count of waste movements within the date window. | 24 / 0 / 24 → 10 / 0 / 24 | — |

### Recommendations
This section emits action records. It uses product inventory, reconciled forecasts, unmet-demand observations, supplier delivery exceptions, and frozen procurement and route comparisons. Stock and forecast evidence uses the newest reconciled snapshot. Demand and procurement evidence follows the selected reporting period. Execution proposals are included only when the shop is a participant and the proposal has a qualifying current state. With no eligible evidence the UI says no recommendation meets the rules.
