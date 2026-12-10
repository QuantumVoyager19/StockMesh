# StockMesh Phase 5 transaction execution

The transaction API turns a server-generated Phase 2–4 plan into a versioned
internal execution record. The existing optimization endpoints remain
read-only. Supplier confirmation, carrier activity, and payment settlement
are local prototype operations. The inventory effects commit to the selected
StockMesh database, so run the demonstration against its disposable fixture.

## Planning and approvals

An administrator submits a typed Phase 4 planning request, approval deadline,
reservation duration and payment terms. The backend retrieves a fresh network
snapshot and runs allocation, procurement and routing itself. It uses the
validated route quantities and apportioned charges, replaces the earlier
freight estimates, and rejects missing routes, unresolved shipments or
prices that cannot be represented exactly as integer paise. The execution
planner uses a supplied or offline matrix because it does not contact external
logistics providers.

The immutable version snapshot contains the relevant forecast date, inventory
movement version and stock balance, prices, participants, route schedule,
planning parameters, original allocation and procurement recommendations and
the supplier quote and discount terms. The recommendation fingerprint prevents
reopening the same plan, and shipment claims prevent two active conversions of
the same recommendation line. A pre-dispatch cancellation, rejection or expiry
releases those claims. The previous proposal and event history remain.

Every supplying and receiving shop approves the same version independently.
The administrator cannot approve for a shop. Revising payment terms or the
approval deadline creates a new version and requires new approvals. To change
quantities, pricing, supplier terms, or routing, cancel the undispatched plan
and use the replacement endpoint. A withdrawal holds the entire affected
execution group and cancels outstanding prototype POs. A replacement runs
Phases 2–4 again with withdrawing or rejecting shops excluded. It therefore
recalculates MOQ, discounts, budgets and freight and cannot inherit approvals.
If the remaining group cannot satisfy those constraints, the API returns a
conflict and keeps the old group closed.

## Lifecycle

```mermaid
stateDiagram-v2
    [*] --> proposed
    proposed --> awaiting_approval
    awaiting_approval --> reserved: all approvals + current stock and forecast
    awaiting_approval --> rejected: shop rejects
    awaiting_approval --> cancelled: withdrawal or administrator cancellation
    awaiting_approval --> expired: approval deadline
    reserved --> scheduled: valid route and supplier confirmations
    reserved --> cancelled: release holds and cancel POs
    reserved --> expired: release holds and cancel POs
    scheduled --> cancelled: before any dispatch
    scheduled --> expired: no shipment dispatched
    scheduled --> dispatched: first authorized pickup
    dispatched --> partially_delivered: partial handover
    dispatched --> delivered: all active lines accounted and some stock accepted
    partially_delivered --> delivered
    dispatched --> disputed
    partially_delivered --> disputed
    delivered --> disputed
    disputed --> dispatched: resolved, still shipping
    disputed --> partially_delivered: resolved, stock still outstanding
    disputed --> delivered: resolved, stock accounted
    disputed --> returned: returns resolved, no accepted stock
    disputed --> failed: losses resolved, no accepted stock
    dispatched --> returned: verified return
    dispatched --> failed: documented loss
    delivered --> completed: all obligations and refunds reconcile
```

`proposed` is recorded at creation before automatic submission for approval.
`reserved` means the approved group is locked. A procurement-only group has
no shop stock to reserve and still requires simulated supplier confirmation.
Each line has its own pickup/depot route, dispatch, in-transit, partial receipt,
held, returned, lost or voided counters. A group can have several simultaneous
line statuses. The expiry sweep releases expired **undispatched** quantities
even after another line has departed. Those in transit remain available for
receipt, return and dispute reconciliation.

### Reservation, scheduling and stock conservation

PostgreSQL takes a row lock on the transaction, then on inventory rows in
ascending shop-product ID order. SQLite uses the existing `BEGIN IMMEDIATE`
writer transaction. Both validate the snapshot and recalculate forecast
freshness, transferable surplus and receiving demand before any reservation.
Recipient commitments not already represented as incoming purchase orders
are included. Each existing inventory operation joins the outer transaction.
An error on any product rolls back earlier holds and their ledger entries.
Generic release cannot consume lifecycle-owned reservations. The one-minute
expiry job uses the existing database lease mechanism, and administrators
can also trigger a sweep explicitly.

Simulated supplier confirmation rechecks the frozen quote validity, aggregate
stock, quantity limits, pack multiples, MOQ and discount tiers. It creates one
linked expected purchase order per buyer line using the existing PO service.
The linked PO may be received only through verified delivery. No retailer
stock changes when that PO is confirmed or dispatched.

Scheduling uses the pinned Phase 4 itinerary, its authorized storage, costs,
dispatch windows and vehicle duty limit. It checks approvals, stock holds,
catalog identity and current forecast protection. When an earlier pickup
is late, later pickups preserve that delay and must still fit their windows.
Invalid dispatch timing or changed terms require revalidation and a freshly
approved replacement. The local prototype has no live traffic, vehicle
presence or external supplier inventory feed.

At peer dispatch, the existing inventory service releases the line's hold
and records the outbound adjustment in the same transaction that adds the
line to in-transit stock, posts the freight expense and writes the audit
event. It does not register a retail sale. At confirmed delivery only the
accepted amount increases stock. A supplier delivery uses the existing
purchase receipt service. Damaged, missing and rejected quantities move to
an unresolved custody bucket and cease to count toward expected PO receipts.
The frozen version retains the original PO quantity. Optional batch numbers
are captured in the receipt event. A PO's unit acquisition cost is populated
only when the amount per unit is exactly representable in paise. The full
line expense remains available for fractional-cost batches.

After dispatch, normal cancellation is unavailable. The original donor
can acknowledge a verified return of unresolved peer stock. The approved
operator can simulate the external supplier receiving a wholesale return.
Only a verified, explicitly resalable peer return within its usable window
returns to source stock. Non-resalable returns remain recorded outside
saleable inventory. The administrator can resolve an open dispute with a
documented loss, and all movements and settlements are compensating entries.
Returns of previously accepted stock require a new transaction. Batch-level
shelf inventory is outside this schema.

## Financial reconciliation

All money is stored in integer paise. Transaction quantities are integer
thousandths of the standardized unit. Indivisible SKU handovers require
whole units. Receipt obligations accrue on accepted quantities. For product
value and platform fees, the per-receipt increment is the difference between
the cumulative integer shares before and after that receipt. Full receipt
therefore accrues the exact approved total. Routed freight is a simulated
incurred obligation at dispatch, even if the shipment is later returned.

Payment, failed payment, credit and refund entries are append-only. The
ledger caps payments by outstanding obligations, credits by existing net
obligations and refunds by recorded overpayment. Authorized credits and
refunds can compensate a completed transaction without reopening it.
Outstanding and refund due are calculated separately. Completion requires no
open dispute, no unresolved inventory and no outstanding money or refund.
The agreed product value and accrued supplier B2B revenue are separate from
projected retail margins. This workflow does not record realized retail profit.

## Endpoint contract

Admin endpoints use `X-Admin-Token`. Shop endpoints use that shop's
`Authorization: Bearer ...` credential. Phase 5 does not accept the demo
shop ID header as approval, handover or inventory authorization. Shop detail
and audit views expose only relevant shipment lines, the shop's own projected
margin, and money that the shop is authorized to see. Supplier acquisition
costs, private thresholds and the full route plan stay in the admin snapshot.

| Endpoint prefix | Methods and suffixes |
| --- | --- |
| `/admin/execution/transactions` | `POST` create, `GET` list, `POST /expire` sweep |
| `/admin/execution/transactions/{id}` | `GET` detail, `GET /audit`, `GET /plan` immutable current snapshot, `POST /terms`, `POST /replan`, `POST /reserve`, `POST /confirm-suppliers`, `POST /schedule`, `POST /dispatch`, `POST /dispatch-grant`, `POST /verification-token`, `POST /cancel`, `POST /returns`, `POST /disputes/resolve`, `POST /settlements`, `POST /complete` |
| `/shops/{shop_id}/execution/transactions` | `GET` relevant transactions |
| `/shops/{shop_id}/execution/transactions/{id}` | `GET` relevant detail, `GET /audit`, `POST /approval`, `POST /deliveries`, `POST /returns`, `POST /disputes`, `POST /settlements`, `POST /cancel` |
| `/execution/shipments/{id}/dispatch` | `POST` with `X-Dispatch-Token` bound to one transaction and shipment line. This scoped simulated-carrier credential grants only dispatch. |

Creation, revisions, approvals, reservation, scheduling, dispatch, receipts,
resolution, returns, cancellation and settlement use `Idempotency-Key`.
The unique actor/key record stores a hash of the command and its committed
response. Identical retries replay the outcome without duplicate effects.
A different payload with the same key returns 409. An ordinary failed
transaction rolls back its command and inventory changes. Failed token
attempts commit their attempt counter and replayable 409 response to prevent
retrying the same request from bypassing attempt tracking. Obsolete versions,
invalid transitions, stale stock and conflicting quantities return 409.
Unknown or unrelated business records return 404 after authentication.

Delivery and return use single-use high-entropy handover codes. Administrators
issue the codes for dispatched lines. Only the receiving business can accept
delivery, and only the peer donor can acknowledge a peer return. Codes are
bound to the transaction, line and purpose, expire after 15 minutes, and
allow five unsuccessful attempts. Rotation invalidates the previous code.
Dispatch grants are separate, scoped and expiring. Raw codes appear once
in the issuing response. Storage, command hashes and audit records carry
no raw tokens. Keep these response bodies and headers out of proxy logs.

Example creation on a fresh synthetic Pune fixture:

```powershell
$plan = .\.venv\Scripts\python.exe scripts/benchmark_logistics.py --example-request --temp-parent .venv |
  Out-String | ConvertFrom-Json
$plan.planning_start = (Get-Date).AddMinutes(2).ToString('o')
$request = @{
  planning = $plan
  approval_deadline = (Get-Date).AddSeconds(90).ToString('o')
  reservation_minutes = 30
  payment_terms = 'Synthetic demonstration, simulated settlement on verified receipt.'
} | ConvertTo-Json -Depth 90
$headers = @{
  'X-Admin-Token' = $env:STOCKMESH_ADMIN_TOKEN
  'Idempotency-Key' = 'demo-execution-proposal-1'
}
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/admin/execution/transactions' `
  -Headers $headers -ContentType 'application/json' -Body $request
```

The sample planning request contains the dated fixture's shop IDs and quote
dates. Replace them with a currently seeded demo's IDs and valid quotes when
running against a different fixture. Creation returns HTTP 201:

```json
{"transaction_id":"<transaction ID>","state":"awaiting_approval","version":1}
```

Each shop submits `{"version":1,"decision":"approved"}` to its approval
endpoint with its own bearer key and an idempotency key. Dispatch and
token issuance receive a `line_id` from transaction detail. An example
handover request is:

```json
{
  "line_id": "transfer:1:4",
  "token": "<one-time delivery token>",
  "canonical_product_id": 1001,
  "received": "4",
  "accepted": "3",
  "damaged": "1",
  "rejected": "0",
  "missing": "0",
  "batch_reference": "synthetic-demo"
}
```

This records three accepted units and one unresolved damaged unit. The
response state is `disputed` until the discrepancy is resolved. All fields,
types and additional requests are exposed through `/docs` and
`/openapi.json`.

## Migrations, verification and demonstration

Paired migration `006` adds execution transactions, version snapshots,
participants, approval decisions, shipment lines and their custody counters,
deduplication claims, command responses, audit events, handover tokens,
disputes, finance entries and scoped dispatch grants. It adds foreign keys,
unique constraints, nonnegative counters and indexes for expiration,
participant lookup, custody and finance queries. Existing inventory,
movements and incoming purchases remain authoritative. There is no data
reset. Stock operations gain an internal caller-owned connection option.

```powershell
$env:DATABASE_URL = "sqlite:///.venv/pytest-execution-app-$PID.sqlite"
.\.venv\Scripts\python.exe -m pytest -q --basetemp ".venv/pytest-execution-$PID" -p no:cacheprovider
.\.venv\Scripts\python.exe scripts/demo_execution.py --temp-parent .venv
```

For the optional PostgreSQL test, set `STOCKMESH_TEST_EXECUTION_POSTGRES_URL`
to an **empty disposable** PostgreSQL database and run
`pytest tests/test_execution_concurrency.py -k postgresql`. The test refuses a
database with an existing migration history. It first seeds migration
001–005 data, upgrades to 006, then races two separately approved proposals
for the same donor inventory using separate database connections. Only one
reservation succeeds. The winning proposal then runs through dispatch,
receipt, and settlement.

The Windows suite passed **184 tests**, including all 171 pre-Phase-5
regressions. The optional PostgreSQL case was skipped in the SQLite run
and passed separately on native PostgreSQL 16.16. The PostgreSQL run
upgraded a populated database, verified the two-connection race, and
completed the winning proposal. The disposable server was stopped.
The Windows OR-Tools bindings emitted three SWIG import deprecation
warnings. Docker Compose was unavailable on the verification host.

In the synthetic demo, forecasting and the Phase 1 graph found one eligible
peer transfer. Phase 2 proposed 39 packs, Phase 3 added 6 packs, and Phase 4
consolidated both lines into one route. Two independent shops approved the
plan. It reserved 39 packs and recorded 45 in transit after dispatch.
Recipient receipt changed the donor from 112 to 73 packs and the recipient
from 2 to 47 packs. The combined on-hand increase was precisely the six
supplier packs. Accepted peer stock moved once. At completion, obligations
and simulated payments were both 129,598 paise, outstanding and in-transit
quantities were zero, and the audit recorded 18 events.

The demo advances an injected simulation clock to the planned events and
never prints handover credentials. The API uses server time.

### Phase 5 files

- `db/migrations/006_sqlite.sql` and `006_postgresql.sql` add lifecycle data.
- `api/execution_schemas.py` and `api/execution_routes.py` define the request,
  response and permission boundaries. `api/app.py` mounts the routes and
  schedules expiration.
- `services/execution_plan.py`, `execution.py`, `execution_store.py`,
  `execution_handover.py`, and `execution_views.py` implement proposal
  validation, atomic execution, idempotency and storage, handovers and
  accounts, and privacy-aware views. `services/inventory.py` composes the
  existing inventory operations into the new transactions.
- `tests/test_execution.py`, `tests/test_execution_concurrency.py` and
  `scripts/demo_execution.py` cover the lifecycle, database race, and demo.
