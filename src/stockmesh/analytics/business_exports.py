import csv
from decimal import Decimal
from io import StringIO


def csv_cell(value):
    if value is None:
        return ""
    text = str(value)
    if isinstance(value, str) and (text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + text
    return text


def report_csv(report, *, trends_only=False):
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("section", "row_type", "key", "label", "product_id", "unit", "value", "basis",
                     "status", "from", "through", "source", "coverage", "definition"))

    def write(values):
        writer.writerow([csv_cell(value) for value in values])

    for section in report.sections:
        if not trends_only:
            for item in section.metrics:
                period = item.period
                write((section.name, "metric", item.key, item.label, item.product_id, item.unit, item.value, item.basis,
                       item.status, period.start if period else report.generated_at.date(),
                       period.end if period else report.generated_at.date(), " | ".join(item.provenance),
                       f"{item.coverage.observed}/{item.coverage.eligible if item.coverage.eligible is not None else '?'} "
                       f"{item.coverage.observation}", item.assumption))
                if item.comparison is not None:
                    comparison = item.comparison
                    write((section.name, "comparison", item.key, item.label, item.product_id, item.unit,
                           comparison.previous_value, item.basis, "available" if comparison.previous_value is not None else "unavailable",
                           comparison.period.start, comparison.period.end, " | ".join(item.provenance), "", comparison.note))
            for record in section.records:
                for key, value in record.values.items():
                    write((section.name, "detail", key, record.label, record.values.get("product_id"),
                           record.values.get("unit"), Decimal(value) if key.endswith("_paise") and value is not None else value,
                           "", "available" if value is not None else "unavailable",
                           report.period.start, report.period.end, " | ".join(report.data_provenance), "", "See section metric definitions"))
        for series in section.trends:
            for point in series.points:
                write((section.name, "trend", series.key, series.label, series.product_id, series.unit, point.value, "",
                       "available" if point.value is not None else "unavailable", max(point.start, report.period.start),
                       point.through, series.provenance, "", f"{report.filters.interval} bucket"
                       + (" (partial period)" if point.partial else "")))
    if not trends_only:
        for item in report.recommendations:
            write(("recommendations", "action", item.metric, item.action, item.product_id, "paise", item.benefit_paise,
                   "estimated", "available" if item.benefit_paise is not None else "unavailable",
                   report.period.start, report.period.end, item.data_quality, item.priority, item.evidence))
    return output.getvalue().encode("utf-8")
