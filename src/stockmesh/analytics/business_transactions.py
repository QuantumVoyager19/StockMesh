from collections import Counter, defaultdict

from stockmesh.analytics.business_common import ZERO, metric, quantity_metrics, ratio, trend, utc
from stockmesh.analytics.business_finance import reconcile
from stockmesh.analytics.business_schemas import ReportRecord, Section
from stockmesh.services.execution_store import units


def handovers(events):
    delivery = defaultdict(list)
    for tx, rows in events.items():
        for row in rows:
            if row["event_type"] in ("delivery_verified", "return_verified"):
                delivery[tx, row["detail"]["line_id"]].append(row)
    return delivery


def transaction_report(lines, events, approvals, balances, period, filters, shop):
    transactions = {line["transaction_id"]: line for line in lines}
    cohort = {tx: row for tx, row in transactions.items() if period.start <= utc(row["created_epoch"]).date() <= period.end}
    start, end = period.bounds
    stage_events = defaultdict(set)
    for tx, items in events.items():
        for event in items:
            if start <= event["occurred_epoch"] < end:
                stage_events[event["event_type"]].add(tx)
    reached = Counter(row["state"] for row in cohort.values())
    approved_count = sum(tx in approvals for tx in cohort)
    approvals_duration = [approvals[tx] - row["created_epoch"] for tx, row in cohort.items()
                          if tx in approvals and approvals[tx] >= row["created_epoch"]]
    completed = stage_events["transaction_completed"]
    counted_return, accepted, durations = defaultdict(list), defaultdict(list), []
    verified = handovers(events)
    completed_lines = partial_lines = dispatched = 0
    cohort_dispatches = set()
    outstanding = set()
    for line in lines:
        key = line["transaction_id"], line["line_id"]
        if (shop is None or shop == line["destination_shop_id"]) and reconcile(balances.get(key, {}))[2]:
            outstanding.add(key[0])
        dispatched_at = line["dispatched_epoch"]
        if dispatched_at is not None and start <= dispatched_at < end:
            dispatched += 1
            if key[0] in cohort:
                cohort_dispatches.add(key[0])
        settled_acceptance = 0
        for record in verified[key]:
            detail = record["detail"]
            when = record["occurred_epoch"]
            period_event = start <= when < end
            group = line["canonical_product_id"], line["unit"]
            if record["event_type"] == "return_verified" and period_event:
                counted_return[group].append(units(detail["quantity_ticks"]))
            if record["event_type"] == "delivery_verified":
                quantity = detail["accepted_ticks"]
                settled_acceptance += quantity
                if period_event and quantity:
                    if line["source_kind"] == "transfer":
                        accepted[group].append(units(quantity))
                    if settled_acceptance == line["quantity_ticks"]:
                        completed_lines += 1
                        if dispatched_at is not None:
                            durations.append(when - dispatched_at)
        if 0 < settled_acceptance < line["quantity_ticks"] and any(
            start <= row["occurred_epoch"] < end and row["event_type"] == "delivery_verified" for row in verified[key]
        ):
            partial_lines += 1

    def count(key, label, value, explanation):
        return metric(key, label, value, "count", "recorded", ("execution_transactions", "execution_events"),
                      explanation, observed=value)

    metrics = [
        count("proposals", "Proposals created", len(cohort), "Distinct transaction groups created within the period."),
        count("approved", "Proposals fully approved", approved_count,
              "Created-window cohort approved by every participant on its current version by period end."),
        count("cohort_dispatched", "Created-cohort groups dispatched", len(cohort_dispatches),
              "Created-window groups with at least one dispatch by period end."),
        count("cohort_completed", "Created-cohort groups completed", len(completed & cohort.keys()),
              "Created-window groups completed by period end."),
        count("scheduled", "Groups scheduled in the period", len(stage_events["approved_route_scheduled"]),
              "Distinct transactions with a scheduling event."),
        count("dispatched", "Shipment lines dispatched", dispatched, "Distinct dispatches within the period."),
        count("completed", "Transactions completed in the period", len(completed),
              "Distinct completion events, including older proposals."),
        count("completed_deliveries", "Fully accepted shipments", completed_lines, "Shipments reaching complete, verified acceptance in this period."),
        count("completed_transfers", "Completed transfer-containing groups",
              len({line["transaction_id"] for line in lines
                   if line["source_kind"] == "transfer" and line["transaction_id"] in completed}),
              "Completed transaction groups with an in-scope peer transfer. Each group is counted once."),
        count("partial_deliveries", "Partially accepted lines", partial_lines, "Lines with acceptance in the period that remain partial as of period end."),
        count("groups_outstanding", "Groups with outstanding settlements", len(outstanding),
              "Groups with any positive outstanding balance on a buyer-visible line as of period end."),
        metric("completion_rate", "Created-cohort completion rate", ratio(len(completed & cohort.keys()), len(cohort)),
               "ratio", "recorded", "execution_events",
               "Created-window groups completed by period end ÷ groups created in the same window.",
               observed=len(completed & cohort.keys()), eligible=len(cohort), observation="proposal groups"),
        metric("approval_time", "Mean approval hours", ratio(sum(approvals_duration), len(approvals_duration) * 3600),
               "hours", "recorded", "execution_approvals",
               "Hours from proposal creation to its final current-version approval. Excludes approvals dated before creation.",
               reason="No approved proposal with a valid creation-to-approval timeline." if not approvals_duration else None,
               partial=len(approvals_duration) < approved_count,
               observed=len(approvals_duration), eligible=len(cohort), observation="proposal groups"),
        metric("delivery_time", "Mean verified delivery hours", ratio(sum(durations), len(durations) * 3600),
               "hours", "recorded", "execution_events", "Dispatch to complete acceptance. Includes fully accepted shipments only.",
               observed=len(durations), eligible=completed_lines, observation="shipment lines"),
    ]
    for status in ("rejected", "cancelled", "expired", "disputed", "returned"):
        metrics.append(count(status, f"{status.title()} created-cohort groups", reached[status],
                             "Current state of distinct groups created during the selected window."))
    metrics.extend(quantity_metrics("redistributed", "Successfully redistributed surplus", accepted, "recorded",
                                    "execution_events", "Sum of accepted peer-transfer quantities by verified delivery date."))
    metrics.extend(quantity_metrics("returned_quantity", "Verified returned stock", counted_return, "recorded",
                                    "execution_events", "Sum of verified returns of unresolved stock."))
    records = [ReportRecord(label=tx, values={
        "transaction_id": tx, "created": utc(line["created_epoch"]).isoformat(), "current_state": line["state"],
        "approved_by_period_end": tx in approvals, "completed_in_period": tx in completed,
        "rejection_reason": "Participant declined; group requires fresh planning" if tx in stage_events["proposal_rejected"] else None,
    }) for tx, line in transactions.items()]
    charts = [
        trend("proposals_over_time", "Proposals created", "count", "execution_transactions",
              [(utc(row["created_epoch"]).date(), ZERO + 1) for row in cohort.values()], period, filters.interval, missing_zero=True),
    ]
    return Section(name="transactions", metrics=metrics, records=records, trends=charts)
