"""Search and filter helpers shared by the student order list and the operator queue."""
from datetime import date

from django.db.models import Q

from .models import Status

MAX_QUERY_LENGTH = 60


def clean_query(raw) -> str:
    """Trim the search text and cap its length so a huge query string is never sent to the database."""
    return (raw or "").replace("\x00", "").strip()[:MAX_QUERY_LENGTH]


def clean_date(raw):
    """A date from a date input (YYYY-MM-DD), or None for anything else."""
    try:
        return date.fromisoformat((raw or "").strip())
    except ValueError:
        return None


def clean_status(raw) -> str:
    """Return a valid Status value, or '' (no filter) for anything else."""
    value = (raw or "").strip().upper()
    return value if value in Status.values else ""


def search_orders(qs, q="", status="", *, by_student=False, date_from=None, date_to=None):
    """Narrow an Order queryset by a text search and/or a status.

    The text matches the tracking code and the uploaded file names. Operators pass by_student=True so
    they can also search by the student's name or email. Unknown statuses are ignored. date_from and date_to
    (inclusive) keep the orders placed on those days.
    """
    q = clean_query(q)
    status = clean_status(status)
    if q:
        cond = Q(tracking_code__icontains=q) | Q(items__file_name__icontains=q)
        if by_student:
            cond |= Q(user__full_name__icontains=q) | Q(user__email__icontains=q)
        qs = qs.filter(cond).distinct()
    if status:
        qs = qs.filter(status=status)
    if date_from:
        qs = qs.filter(created_at__date__gte=date_from)  # the day the order was placed, in the shop's time zone
    if date_to:
        qs = qs.filter(created_at__date__lte=date_to)
    return qs
