"""Aggregated transaction records for audits (F-07): finished orders summed by day, week, month or year.

An order is counted on the day it was marked COMPLETED, read from the status log (BR-13), not on the day it was
placed. Only totals are shown, never names or files. The figures come from the stored order totals, so a later
change to the print rates never changes a past report (BR-09).
"""
import csv
from datetime import date, datetime, time, timedelta

from django.db.models import F, Sum
from django.utils import timezone

from .models import OrderItem, OrderStatusLog, Status

PERIODS = {"day": "Daily", "week": "Weekly", "month": "Monthly", "year": "Yearly"}
SHOWN = {"day": 31, "week": 26, "month": 24, "year": 10}  # rows on screen; the CSV always holds every period
DETAIL_PAGE_SIZE = 50  # orders per page when a period is opened; the CSV always holds every order


def period_start(d: date, period: str) -> date:
    if period == "week":
        return d - timedelta(days=d.weekday())  # weeks run Monday to Sunday
    if period == "month":
        return d.replace(day=1)
    if period == "year":
        return d.replace(month=1, day=1)
    return d


def period_label(start: date, period: str) -> str:
    if period == "week":
        end = start + timedelta(days=6)
        return f"{start:%b} {start.day} \u2013 {end:%b} {end.day}, {end.year}"
    if period == "month":
        return f"{start:%B %Y}"
    if period == "year":
        return str(start.year)
    return f"{start:%b} {start.day}, {start.year}"


def _transitions(new_status):
    """Status log rows that moved an order INTO new_status (a log row with the same old and new status, such as
    'files deleted', is not a transition)."""
    return OrderStatusLog.objects.filter(new_status=new_status).exclude(previous_status=new_status)


def build_report(period: str) -> dict:
    """Rows newest first: {start, label, orders, pages, revenue, cancelled}, plus a totals row."""
    if period not in PERIODS:
        period = "day"
    rows: dict[date, dict] = {}

    def row(d):
        start = period_start(d, period)
        return rows.setdefault(start, {"start": start, "label": period_label(start, period),
                                       "orders": 0, "pages": 0, "revenue": 0, "cancelled": 0})

    done = _transitions(Status.COMPLETED)
    pages_by_order = dict(
        OrderItem.objects.filter(order__in=done.values("order"))
        .values_list("order_id").annotate(p=Sum(F("page_count") * F("copies"))))
    for order_id, changed_at, total in done.values_list("order_id", "changed_at", "order__total_amount"):
        r = row(timezone.localtime(changed_at).date())
        r["orders"] += 1
        r["revenue"] += total
        r["pages"] += pages_by_order.get(order_id, 0) or 0
    for (changed_at,) in _transitions(Status.CANCELLED).values_list("changed_at"):
        row(timezone.localtime(changed_at).date())["cancelled"] += 1

    ordered = [rows[k] for k in sorted(rows, reverse=True)]
    totals = {"orders": sum(r["orders"] for r in ordered), "pages": sum(r["pages"] for r in ordered),
              "revenue": sum(r["revenue"] for r in ordered), "cancelled": sum(r["cancelled"] for r in ordered)}
    return {"period": period, "title": PERIODS[period], "rows": ordered, "shown": ordered[:SHOWN[period]],
            "hidden": max(0, len(ordered) - SHOWN[period]), "totals": totals}


def write_csv(response, report: dict) -> None:
    out = csv.writer(response)
    out.writerow(["Period", "Period start", "Orders completed", "Pages printed", "Revenue collected (PHP)",
                  "Orders cancelled"])
    for r in report["rows"]:
        out.writerow([r["label"], r["start"].isoformat(), r["orders"], r["pages"], f"{r['revenue']:.2f}",
                      r["cancelled"]])
    t = report["totals"]
    out.writerow(["Total", "", t["orders"], t["pages"], f"{t['revenue']:.2f}", t["cancelled"]])


def period_end(start: date, period: str) -> date:
    """The first day after the period that begins on `start`."""
    if period == "week":
        return start + timedelta(days=7)
    if period == "month":
        return date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    if period == "year":
        return date(start.year + 1, 1, 1)
    return start + timedelta(days=1)


def parse_start(raw, period: str):
    """A date from the URL, moved to the first day of its period. None when it is missing or not a date."""
    try:
        return period_start(date.fromisoformat(raw), period)
    except (TypeError, ValueError):
        return None


def build_detail(period: str, start: date) -> dict:
    """The orders behind one row of the report: finished and cancelled in the period, oldest first.

    Order codes, times, pages and totals only. Names and files are never shown here either."""
    if period not in PERIODS:
        period = "day"
    tz = timezone.get_current_timezone()
    lo = timezone.make_aware(datetime.combine(start, time.min), tz)
    hi = timezone.make_aware(datetime.combine(period_end(start, period), time.min), tz)

    done = _transitions(Status.COMPLETED).filter(changed_at__gte=lo, changed_at__lt=hi)
    pages_by_order = dict(
        OrderItem.objects.filter(order__in=done.values("order"))
        .values_list("order_id").annotate(p=Sum(F("page_count") * F("copies"))))
    completed = [{"order_id": oid, "code": code, "at": timezone.localtime(at), "total": total,
                  "pages": pages_by_order.get(oid, 0) or 0}
                 for oid, code, at, total in done.order_by("changed_at")
                 .values_list("order_id", "order__tracking_code", "changed_at", "order__total_amount")]
    cancelled_logs = _transitions(Status.CANCELLED).filter(changed_at__gte=lo, changed_at__lt=hi)
    cancelled = [{"order_id": oid, "code": code, "at": timezone.localtime(at), "total": total}
                 for oid, code, at, total in cancelled_logs.order_by("changed_at")
                 .values_list("order_id", "order__tracking_code", "changed_at", "order__total_amount")]
    return {"period": period, "title": PERIODS[period], "start": start, "label": period_label(start, period),
            "completed": completed, "cancelled": cancelled,
            "totals": {"orders": len(completed), "pages": sum(c["pages"] for c in completed),
                       "revenue": sum(c["total"] for c in completed), "cancelled": len(cancelled)}}


def write_detail_csv(response, detail: dict) -> None:
    out = csv.writer(response)
    out.writerow(["Tracking code", "Result", "Date and time", "Pages printed", "Total (PHP)"])
    for c in detail["completed"]:
        out.writerow([c["code"], "Completed", f"{c['at']:%Y-%m-%d %H:%M}", c["pages"], f"{c['total']:.2f}"])
    for c in detail["cancelled"]:
        out.writerow([c["code"], "Cancelled", f"{c['at']:%Y-%m-%d %H:%M}", "", f"{c['total']:.2f}"])

