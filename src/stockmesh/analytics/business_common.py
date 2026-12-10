from collections import defaultdict
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from stockmesh.analytics.business_schemas import Coverage, Metric, Trend, TrendPoint
from stockmesh.preprocessing.units import normalize_unit


ZERO = Decimal(0)


def number(value) -> Decimal:
    return Decimal(str(value))


def paise(rupees) -> int:
    return int((number(rupees) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def ratio(numerator, denominator):
    return number(numerator) / number(denominator) if denominator else None


def metric(key, label, value, unit, basis, source, explanation, *, observed=0, eligible=None,
           observation="records", reason=None, product_id=None, cohort_unit=None, partial=False):
    return Metric(
        key=key, label=label, value=value, unit=unit, basis=basis,
        provenance=(source,) if isinstance(source, str) else source, assumption=explanation,
        coverage=Coverage(observed=observed, eligible=eligible, observation=observation),
        status="unavailable" if value is None else "partial" if partial else "available",
        reason=reason if value is not None else reason or "No qualifying supporting records",
        product_id=product_id, cohort_unit=cohort_unit,
    )


def quantity_metrics(key, label, quantities, basis, source, explanation):
    return [
        metric(key, label, sum(values, ZERO), unit, basis, source, explanation,
               product_id=product, observed=len(values))
        for (product, unit), values in sorted(quantities.items())
    ]


def utc(epoch) -> datetime:
    return datetime.fromtimestamp(epoch, timezone.utc)


def as_date(value) -> date:
    return date.fromisoformat(str(value)[:10])


def product_unit(row):
    try:
        return row["canonical_product_id"], normalize_unit(row["unit"])
    except ValueError:
        return None


def bucket(day: date, interval: str) -> date:
    if interval == "week":
        return day - timedelta(days=day.weekday())
    if interval == "month":
        return day.replace(day=1)
    return day


def trend(key, label, unit, provenance, daily, period, interval, *, product_id=None, missing_zero=False):
    values = defaultdict(list)
    for day, value in daily:
        if period.start <= day <= period.end:
            values[bucket(day, interval)].append(value)
    starts = sorted({bucket(period.start + timedelta(days=offset), interval)
                     for offset in range(period.day_count)})
    points = []
    today = datetime.now(timezone.utc).date()
    for day in starts:
        full_end = day + timedelta(days=6) if interval == "week" else (
            day.replace(day=monthrange(day.year, day.month)[1]) if interval == "month" else day
        )
        through = min(full_end, period.end)
        points.append(TrendPoint(start=day, through=through,
                                 partial=day < period.start or through < full_end or through == today,
                                 value=sum(values[day], ZERO) if values[day] or missing_zero else None))
    return Trend(key=key, label=label, unit=unit, provenance=provenance, product_id=product_id, points=points)
