import logging
import os
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, SuspiciousFileOperation, ValidationError
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.text import get_valid_filename
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import operator_required, student_required
from catalog.models import PrintRate, Shop

from . import reports as report_tools
from . import services, storage
from .dashboards import queue_groups
from .forms import DocumentFormSet, NotesForm
from .live import change_message, live_context, parse_since, scope_for, version_for
from .models import BindingType, Order, OrderItem, Status
from .qr import QR_STATUSES, qr_svg, track_url
from .scan import parse_code
from .search import clean_date, clean_query, clean_status, search_orders
from .services import ItemSpec

DRAFT_KEY = "printq_draft"
ORDERS_PER_PAGE = 25
logger = logging.getLogger(__name__)


def _error_text(exc):
    return " ".join(exc.messages) if isinstance(exc, ValidationError) else (str(exc) or "Not allowed.")


def _safe_file_name(raw: str) -> str:
    try:
        name = get_valid_filename(os.path.basename(raw))
    except SuspiciousFileOperation:
        name = ""
    if not name:
        return "document.pdf"
    stem, ext = os.path.splitext(name)
    ext = ext or ".pdf"
    return stem[: 255 - len(ext)] + ext


def _draft_specs(draft) -> list[ItemSpec]:
    return [ItemSpec(rate_id=i["rate_id"], file_name=i["file_name"], file_url=i["file_url"],
                     file_size_mb=Decimal(i["file_size_mb"]), page_count=i["page_count"],
                     copies=i["copies"], binding_type=i["binding_type"]) for i in draft["items"]]


def _draft_paths(draft) -> list[str]:
    return [i["file_url"] for i in draft["items"]]


def _next_url(request):
    """The page a form was sent from (its `next` value), if it is a path on this site; otherwise None."""
    nxt = request.POST.get("next", "")
    safe = nxt.startswith("/") and url_has_allowed_host_and_scheme(
        nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure())
    return nxt if safe else None


@student_required
def my_orders(request):
    q = clean_query(request.GET.get("q"))
    status = clean_status(request.GET.get("status"))
    orders = search_orders(Order.objects.filter(user=request.user), q, status).order_by("-created_at")
    return render(request, "orders/my_orders.html", {
        "orders": orders, "q": q, "status": status, "statuses": Status.choices,
        "filtered": bool(q or status), "live": live_context(request, "auto"),
    })


@login_required
@require_GET
def live(request):
    """Cheap change check: 204 when the page's version is current, else JSON with the new version and a message."""
    scope = scope_for(request.user)
    if scope is None:
        raise PermissionDenied
    current = version_for(scope)
    seen = request.GET.get("v", "")
    if seen == current:
        response = HttpResponse(status=204)
    else:
        response = JsonResponse({
            "version": current,
            "message": change_message(request.user, scope, parse_since(seen)),
        })
    response["Cache-Control"] = "no-store"
    return response


@student_required
def new_order(request):
    if DRAFT_KEY in request.session:
        messages.info(request, "You have an order waiting for confirmation. Place it or discard it first.")
        return redirect("orders:confirm_order")
    shop = Shop.current()
    if shop is not None and not shop.is_active:
        return render(request, "orders/new_order.html", {"paused": True, "rates": PrintRate.objects.filter(is_active=True)})
    if request.method == "POST":
        formset = DocumentFormSet(request.POST, request.FILES, prefix="docs")
        notes_form = NotesForm(request.POST)
        if formset.is_valid() and notes_form.is_valid():
            try:
                services.purge_abandoned_uploads()
            except Exception:  # housekeeping must never block a new order
                logger.exception("Could not purge abandoned uploads")
            items, uploaded = [], []
            try:
                for form in formset.filled_forms():
                    f = form.cleaned_data["file"]
                    path = storage.build_object_path(request.user.pk)
                    uploaded.append(path)
                    services.record_upload(request.user, path)  # first, so a crash leaves a trace
                    storage.upload_file(f, path)
                    items.append({
                        "rate_id": form.cleaned_data["rate"].pk,
                        "file_name": _safe_file_name(f.name),
                        "file_url": path,
                        "file_size_mb": str(form.size_mb),
                        "page_count": form.page_count,
                        "copies": form.cleaned_data["copies"],
                        "binding_type": form.cleaned_data["binding_type"],
                    })
            except (storage.StorageError, OSError):
                services.discard_uploads(uploaded)
                messages.error(request, "Upload failed. Please try again.")
            else:
                request.session[DRAFT_KEY] = {"notes": notes_form.cleaned_data["notes"], "items": items}
                return redirect("orders:confirm_order")
    else:
        formset = DocumentFormSet(prefix="docs")
        notes_form = NotesForm()
    rates = PrintRate.objects.filter(is_active=True)
    return render(request, "orders/new_order.html", {"formset": formset, "notes_form": notes_form, "rates": rates})


@student_required
def confirm_order(request):
    draft = request.session.get(DRAFT_KEY)
    if not draft:
        messages.info(request, "There is no order waiting to be confirmed.")
        return redirect("orders:new_order")
    specs = _draft_specs(draft)
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "discard":
            request.session.pop(DRAFT_KEY, None)
            services.discard_uploads(_draft_paths(draft))
            messages.info(request, "Draft discarded.")
            return redirect("orders:new_order")
        if action == "confirm":
            request.session.pop(DRAFT_KEY, None)
            try:
                order = services.confirm_draft(request.user, specs, draft["notes"])
            except services.DraftAlreadyPlaced:
                order = Order.objects.filter(user=request.user, items__file_url__in=_draft_paths(draft)).first()
                messages.info(request, f"Order {order.tracking_code} was already placed.")
                return redirect("orders:order_detail", order_id=order.pk)
            except (ValidationError, PermissionDenied) as exc:
                services.discard_uploads(_draft_paths(draft))
                messages.error(request, _error_text(exc))
                return redirect("orders:new_order")
            messages.success(request, f"Order {order.tracking_code} placed.")
            return redirect("orders:order_detail", order_id=order.pk)
        return HttpResponseBadRequest("Unknown action.")
    try:
        lines, total = services.quote_items(specs)
    except ValidationError as exc:
        request.session.pop(DRAFT_KEY, None)
        services.discard_uploads(_draft_paths(draft))
        messages.error(request, _error_text(exc))
        return redirect("orders:new_order")
    for line in lines:
        line.binding_label = BindingType(line.spec.binding_type).label
    return render(request, "orders/confirm_order.html", {"lines": lines, "total": total, "notes": draft["notes"]})


@operator_required
def download_item(request, item_id):
    item = get_object_or_404(OrderItem, pk=item_id)
    if not item.file_url:  # the file was deleted on the student's request
        raise Http404
    backend = storage.get_backend()
    try:
        url = backend.signed_url(item.file_url, download_name=item.file_name)
        if url:
            return redirect(url)
        return FileResponse(backend.open(item.file_url), as_attachment=True, filename=item.file_name,
                            content_type="application/pdf")
    except storage.StorageError:
        raise Http404


@login_required
def order_detail(request, order_id):
    order = get_object_or_404(Order.objects.select_related("user"), pk=order_id)
    if request.user.is_student and order.user_id != request.user.pk:
        raise Http404
    is_owner_student = request.user.is_student and order.user_id == request.user.pk
    qr = None
    if is_owner_student and order.status in QR_STATUSES:
        qr = qr_svg(track_url(request, order), title=f"QR code for order {order.tracking_code}")
    items = list(order.items.select_related("rate"))
    return render(request, "orders/order_detail.html", {
        "order": order,
        "qr_svg": qr,
        "items": items,
        "logs": order.status_logs.select_related("changed_by"),
        "can_cancel": order.can_cancel and is_owner_student,
        "can_edit": order.status == Status.PENDING and is_owner_student,
        "can_delete_files": (is_owner_student or request.user.is_admin)
                            and order.status in services.FILE_DELETE_STATUSES
                            and any(i.file_url for i in items),
        "files_deleted": any(not i.file_url for i in items),
        "live": live_context(request, "auto") if is_owner_student else None,
    })


@require_POST
@login_required
def delete_files(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    if not request.user.is_admin and not (request.user.is_student and order.user_id == request.user.pk):
        raise Http404  # someone else's order looks like a missing page
    try:
        services.delete_order_files(order.pk, request.user)
        messages.success(request, f"The files of order {order.tracking_code} were deleted. The order record and its history are kept.")
    except (ValidationError, PermissionDenied) as exc:
        messages.error(request, _error_text(exc))
    return redirect("orders:order_detail", order_id=order.pk)


@student_required
def edit_notes(request, order_id):
    order = get_object_or_404(Order, pk=order_id, user=request.user)
    if order.status != Status.PENDING:
        messages.error(request, "Notes can only be changed while the order is pending.")
        return redirect("orders:order_detail", order_id=order.pk)
    if request.method == "POST":
        form = NotesForm(request.POST)
        if form.is_valid():
            try:
                services.update_notes(order.pk, request.user, form.cleaned_data["notes"])
            except (ValidationError, PermissionDenied) as exc:
                messages.error(request, _error_text(exc))
            else:
                messages.success(request, f"Notes updated for {order.tracking_code}.")
                return redirect("orders:order_detail", order_id=order.pk)
    else:
        form = NotesForm(initial={"notes": order.notes or ""})
    return render(request, "orders/edit_notes.html", {"order": order, "form": form})


@require_POST
@student_required
def cancel(request, order_id):
    order = get_object_or_404(Order, pk=order_id, user=request.user)
    try:
        services.cancel_order(order.pk, request.user)
        messages.success(request, f"Order {order.tracking_code} cancelled.")
    except (ValidationError, PermissionDenied) as exc:
        messages.error(request, _error_text(exc))
    return redirect("orders:order_detail", order_id=order.pk)


@operator_required
def queue(request):
    q = clean_query(request.GET.get("q"))
    return render(request, "orders/queue.html", {
        "groups": queue_groups(q), "q": q, "live": live_context(request, "notify"),
    })


@operator_required
def all_orders(request):
    """Every order, newest first, including completed and cancelled ones, with search, status and date filters."""
    q = clean_query(request.GET.get("q"))
    status = clean_status(request.GET.get("status"))
    date_from, date_to = clean_date(request.GET.get("from")), clean_date(request.GET.get("to"))
    if date_from and date_to and date_from > date_to:
        messages.warning(request, "The start date is after the end date, so the dates were not used.")
        date_from = date_to = None
    orders = search_orders(Order.objects.select_related("user").prefetch_related("items"), q, status,
                           by_student=True, date_from=date_from, date_to=date_to).order_by("-created_at", "-pk")
    page = Paginator(orders, ORDERS_PER_PAGE).get_page(request.GET.get("page"))
    filters = {"q": q, "status": status, "from": date_from and date_from.isoformat(),
               "to": date_to and date_to.isoformat()}
    return render(request, "orders/all_orders.html", {
        "page": page, "q": q, "status": status, "statuses": Status.choices,
        "date_from": date_from, "date_to": date_to,
        "filtered": any(filters.values()),
        "query": urlencode({k: v for k, v in filters.items() if v}),  # the filters, kept in the page links
    })


@operator_required
def scan(request):
    """The QR scanner page: camera, photo and manual entry all go through scan_lookup."""
    return render(request, "orders/scan.html")


@operator_required
@require_GET
def scan_lookup(request):
    """Open the order for a scanned or typed code. Accepts a bare code or the tracking link a QR code holds."""
    code = parse_code(request.GET.get("code", ""))
    if code is None:
        messages.error(request, "That is not a PrintQ tracking code. It looks like PQ-2026-0001.")
        return redirect("orders:scan")
    order = Order.objects.filter(tracking_code=code).first()
    if order is None:
        messages.error(request, f"No order found for {code}.")
        return redirect("orders:scan")
    return redirect("orders:order_detail", order_id=order.pk)


@require_POST
@operator_required
def advance(request, order_id):
    new_status = request.POST.get("status", "")
    try:
        if new_status not in Status.values:
            raise ValidationError("Unknown status.")
        order = services.transition_status(order_id, new_status, request.user)
        messages.success(request, f"{order.tracking_code} is now {order.get_status_display()}.")
    except Order.DoesNotExist:
        raise Http404
    except (ValidationError, PermissionDenied) as exc:
        messages.error(request, _error_text(exc))
    return redirect(_next_url(request) or "home")  # back to the order or queue the button was on


@require_POST
@operator_required
def shop_status(request):
    shop = Shop.current()
    if shop is None:
        messages.error(request, "No shop is set up yet.")
        return redirect("home")
    action = request.POST.get("action")
    if action == "pause":
        shop.is_active = False
        messages.success(request, "Online orders paused. Students can't place new orders until you resume.")
    elif action == "resume":
        shop.is_active = True
        messages.success(request, "Online orders resumed.")
    else:
        return HttpResponseBadRequest("Unknown action.")
    shop.save(update_fields=["is_active"])
    return redirect(_next_url(request) or "home")


@login_required
def track(request):
    code = clean_query(request.GET.get("code")).upper()
    order = None
    if code:
        orders = Order.objects.filter(tracking_code=code)
        if request.user.is_student:
            orders = orders.filter(user=request.user)  # a student can track only their own orders
        order = orders.first()
    return render(request, "orders/track.html", {"code": code, "order": order, "searched": bool(code)})


@login_required
def reports(request):
    """Totals of finished orders by day, week, month or year, for audits. Operators and admins; no personal data."""
    if not (request.user.is_operator or request.user.is_admin):
        raise PermissionDenied
    report = report_tools.build_report(request.GET.get("period", "day"))
    start = report_tools.parse_start(request.GET.get("start"), report["period"])
    if start:  # one row of the report: the orders behind it
        detail = report_tools.build_detail(report["period"], start)
        if request.GET.get("format") == "csv":
            response = HttpResponse(content_type="text/csv; charset=utf-8")
            response["Content-Disposition"] = (
                f'attachment; filename="printq-{report["period"]}-{start:%Y%m%d}-orders.csv"')
            report_tools.write_detail_csv(response, detail)
            return response
        return render(request, "orders/reports.html", {
            "report": report, "periods": report_tools.PERIODS, "detail": detail,
            # long periods are split into pages; the totals above still count every order
            "completed_page": Paginator(detail["completed"], report_tools.DETAIL_PAGE_SIZE).get_page(request.GET.get("page")),
            "cancelled_page": Paginator(detail["cancelled"], report_tools.DETAIL_PAGE_SIZE).get_page(request.GET.get("cpage")),
        })
    if request.GET.get("format") == "csv":
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = (
            f'attachment; filename="printq-{report["period"]}-report-{timezone.localdate():%Y%m%d}.csv"')
        report_tools.write_csv(response, report)
        return response
    return render(request, "orders/reports.html", {"report": report, "periods": report_tools.PERIODS})

