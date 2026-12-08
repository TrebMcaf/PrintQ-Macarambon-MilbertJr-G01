"""Order business logic. Views call these functions; they never write order rows directly."""
import secrets
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from catalog.models import PrintRate, Shop

from . import storage
from .models import (ALLOWED_TRANSITIONS, BindingType, Order, OrderItem, OrderStatusLog, PendingUpload,
                     Status)

FILE_DELETE_STATUSES = (Status.COMPLETED, Status.CANCELLED)
MAX_FILE_MB = Decimal("25.00")
UPLOAD_MAX_AGE = timedelta(hours=24)  # an unconfirmed upload older than this is deleted
PURGE_BATCH = 20


class DraftAlreadyPlaced(ValidationError):
    """This draft has already become an order. Its files belong to that order."""


class DraftExpired(ValidationError):
    """The uploaded files of this draft are no longer waiting for an order."""


@dataclass
class ItemSpec:
    rate_id: int
    file_name: str
    file_url: str
    file_size_mb: Decimal
    page_count: int
    copies: int = 1
    binding_type: str = BindingType.NONE


def generate_tracking_code() -> str:
    """PQ-YYYY-NNNN (12 chars, BR-03). Retries until unused."""
    year = timezone.localdate().year
    for _ in range(20):
        code = f"PQ-{year}-{secrets.randbelow(10000):04d}"
        if not Order.objects.filter(tracking_code=code).exists():
            return code
    raise RuntimeError("Could not generate a unique tracking code")


def line_subtotal(unit_price: Decimal, page_count: int, copies: int) -> Decimal:
    return (unit_price * page_count * copies).quantize(Decimal("0.01"))


@dataclass
class QuoteLine:
    spec: ItemSpec
    rate: PrintRate
    unit_price: Decimal
    subtotal: Decimal


def quote_items(items: list[ItemSpec]) -> tuple[list[QuoteLine], Decimal]:
    """Price a draft order without writing anything (F-03 review step)."""
    rates = PrintRate.objects.in_bulk([i.rate_id for i in items])
    lines = []
    total = Decimal("0.00")
    for spec in items:
        rate = rates.get(spec.rate_id)
        if rate is None or not rate.is_active:
            raise ValidationError("Selected print option is no longer available.")
        subtotal = line_subtotal(rate.price_per_page, spec.page_count, spec.copies)
        lines.append(QuoteLine(spec=spec, rate=rate, unit_price=rate.price_per_page, subtotal=subtotal))
        total += subtotal
    return lines, total


@transaction.atomic
def place_order(user, items: list[ItemSpec], notes: str = "") -> Order:
    """Create an order with price snapshots (BR-09) and an initial audit log (BR-13)."""
    if not user.is_student:
        raise PermissionDenied("Only students can place orders.")
    if not items:
        raise ValidationError("An order needs at least one document.")

    shop = Shop.current()
    if shop is None or not shop.is_active:
        raise ValidationError("The print shop is not accepting orders right now.")

    rates = PrintRate.objects.in_bulk([i.rate_id for i in items])
    order = Order.objects.create(
        shop=shop, user=user, tracking_code=generate_tracking_code(), notes=notes or None
    )

    total = Decimal("0.00")
    for spec in items:
        rate = rates.get(spec.rate_id)
        if rate is None or not rate.is_active:
            raise ValidationError("Selected print option is no longer available.")
        if not (Decimal("0") < Decimal(spec.file_size_mb) <= MAX_FILE_MB):  # BR-06
            raise ValidationError(f"{spec.file_name} exceeds the 25 MB limit.")
        if spec.page_count < 1 or spec.copies < 1:  # BR-07, BR-08
            raise ValidationError("Page count and copies must be at least 1.")

        subtotal = line_subtotal(rate.price_per_page, spec.page_count, spec.copies)
        OrderItem.objects.create(
            order=order,
            rate=rate,
            file_name=spec.file_name,
            file_url=spec.file_url,
            file_size_mb=spec.file_size_mb,
            page_count=spec.page_count,
            copies=spec.copies,
            binding_type=spec.binding_type,
            unit_price=rate.price_per_page,  # locked snapshot
            subtotal=subtotal,
        )
        total += subtotal

    order.total_amount = total
    order.save(update_fields=["total_amount", "updated_at"])
    OrderStatusLog.objects.create(order=order, changed_by=user, previous_status=None, new_status=Status.PENDING)
    return order


@transaction.atomic
def transition_status(order_id: int, new_status: str, user) -> Order:
    """The only way to change an order's status. Locks the row, checks the state machine, logs it."""
    order = Order.objects.select_for_update().get(pk=order_id)
    current = Status(order.status)
    new = Status(new_status)

    if new not in ALLOWED_TRANSITIONS[current]:
        raise ValidationError(f"Cannot move order from {current} to {new}.")

    if new == Status.CANCELLED:
        # BR-12: only the student who placed a PENDING order may cancel it.
        if not user.is_student or order.user_id != user.pk:
            raise PermissionDenied("Only the student who placed this order can cancel it.")
    elif not user.is_operator:
        raise PermissionDenied("Only operators can advance orders.")

    order.status = new
    order.save(update_fields=["status", "updated_at"])
    OrderStatusLog.objects.create(order=order, changed_by=user, previous_status=current, new_status=new)
    return order


def cancel_order(order_id: int, user) -> Order:
    return transition_status(order_id, Status.CANCELLED, user)


MAX_NOTES_LENGTH = 500


@transaction.atomic
def update_notes(order_id: int, user, notes: str) -> Order:
    """Let a student change the notes on their own order while it is still PENDING.

    Files, copies and the locked prices (BR-09) are not editable; only the free-text notes are.
    """
    order = Order.objects.select_for_update().get(pk=order_id)
    if not user.is_student or order.user_id != user.pk:
        raise PermissionDenied("You can only edit your own orders.")
    if order.status != Status.PENDING:
        raise ValidationError("Notes can only be changed while the order is pending.")
    notes = (notes or "").strip()
    if len(notes) > MAX_NOTES_LENGTH:
        raise ValidationError(f"Notes can be at most {MAX_NOTES_LENGTH} characters.")
    order.notes = notes or None
    order.save(update_fields=["notes", "updated_at"])
    return order


REMOVED_FILE_NAME = "File removed"


@transaction.atomic
def delete_order_files(order_id: int, user) -> int:
    """Delete the stored files and file names of a finished order, on request (data privacy).

    Only the student who placed the order, or an admin, may do this, and only once the order is COMPLETED
    or CANCELLED. The order, its totals, pages, copies, prices and status history are kept (BR-16). The
    deletion itself is recorded as a status log row whose previous and new status are the same.
    Storage is cleared first: if it fails nothing in the database changes, so the request can be retried.
    """
    order = Order.objects.select_for_update().get(pk=order_id)
    owner = user.is_student and order.user_id == user.pk
    if not (owner or user.is_admin):
        raise PermissionDenied("You can only delete the files of your own orders.")
    if order.status not in FILE_DELETE_STATUSES:
        raise ValidationError("Files can be deleted once the order is completed or cancelled.")
    items = list(order.items.select_for_update().exclude(file_url=""))
    if not items:
        raise ValidationError("The files of this order were already deleted.")
    if not storage.delete_files([i.file_url for i in items]):
        raise ValidationError("The files could not be deleted right now. Please try again.")
    OrderItem.objects.filter(pk__in=[i.pk for i in items]).update(file_name=REMOVED_FILE_NAME, file_url="")
    OrderStatusLog.objects.create(order=order, changed_by=user, previous_status=order.status,
                                  new_status=order.status)
    order.save(update_fields=["updated_at"])
    return len(items)


def record_upload(user, path: str) -> None:
    """Remember a stored file until an order uses it or it is deleted."""
    PendingUpload.objects.create(user=user, file_url=path)


@transaction.atomic
def confirm_draft(user, items: list[ItemSpec], notes: str = "") -> Order:
    """Turn a draft into one order. Claiming the upload records first means a draft is used only once."""
    paths = [i.file_url for i in items]
    claimed, _ = PendingUpload.objects.filter(user=user, file_url__in=paths).delete()
    if claimed != len(paths):
        if OrderItem.objects.filter(order__user=user, file_url__in=paths).exists():
            raise DraftAlreadyPlaced("This order has already been placed.")
        raise DraftExpired("Your upload expired. Please upload the files again.")
    return place_order(user, items, notes)


@transaction.atomic
def discard_uploads(paths) -> int:
    """Delete files that no order uses, and their records. Never touches the files of a placed order."""
    rows = list(PendingUpload.objects.select_for_update().filter(file_url__in=list(paths)))
    if not rows or not storage.delete_files([r.file_url for r in rows]):
        return 0  # nothing to do, or storage failed: keep the records so a later purge retries
    PendingUpload.objects.filter(pk__in=[r.pk for r in rows]).delete()
    return len(rows)


def purge_abandoned_uploads(limit: int = PURGE_BATCH) -> int:
    """Delete up to `limit` uploads that were never confirmed or discarded."""
    old = PendingUpload.objects.filter(created_at__lt=timezone.now() - UPLOAD_MAX_AGE).order_by("created_at")
    paths = list(old.values_list("file_url", flat=True)[:limit])
    return discard_uploads(paths) if paths else 0
