import io
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from catalog.models import ColorMode, PaperSize, PrintRate, Shop
from orders import services, storage
from orders.models import Order, OrderItem, OrderStatusLog, Status
from orders.services import ItemSpec

from .utils import LocalStorageTestMixin, make_pdf


class DeleteFilesTests(LocalStorageTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        Shop.objects.create(name="Shop", location="Here")
        self.rate = PrintRate.objects.create(paper_size=PaperSize.A4, color_mode=ColorMode.MONO,
                                             price_per_page=Decimal("2.00"))
        self.student = User.objects.create_user("s1@x.test", "pw-123456", full_name="S One")
        self.other = User.objects.create_user("s2@x.test", "pw-123456", full_name="S Two")
        self.operator = User.objects.create_user("op@x.test", "pw-123456", full_name="Op", role=Role.OPERATOR)
        self.admin = User.objects.create_user("ad@x.test", "pw-123456", full_name="Ad", role=Role.ADMIN)
        self.order = self.make_order(self.student)

    def make_order(self, user, name="thesis.pdf"):
        path = storage.build_object_path(user.pk)
        storage.upload_file(io.BytesIO(make_pdf(3)), path)
        return services.place_order(user, [ItemSpec(
            rate_id=self.rate.pk, file_name=name, file_url=path,
            file_size_mb=Decimal("1.00"), page_count=3, copies=2)])

    def finish(self, order, status=Status.COMPLETED):
        if status == Status.CANCELLED:
            services.cancel_order(order.pk, order.user)
            return
        for s in (Status.PRINTING, Status.READY, Status.COMPLETED):
            services.transition_status(order.pk, s, self.operator)

    def url(self, order=None):
        return reverse("orders:delete_files", args=[(order or self.order).pk])

    def file_exists(self, order=None):
        item = (order or self.order).items.get()
        return (self.media_root / item.file_url).is_file() if item.file_url else False

    # --- service
    def test_student_deletes_files_of_completed_order(self):
        self.finish(self.order)
        path = self.order.items.get().file_url
        self.assertTrue((self.media_root / path).is_file())
        self.assertEqual(services.delete_order_files(self.order.pk, self.student), 1)
        self.assertFalse((self.media_root / path).exists())
        item = self.order.items.get()
        self.assertEqual((item.file_name, item.file_url), (services.REMOVED_FILE_NAME, ""))

    def test_record_prices_and_history_are_kept(self):
        self.finish(self.order)
        before = Order.objects.get(pk=self.order.pk)
        logs = self.order.status_logs.count()
        services.delete_order_files(self.order.pk, self.student)
        order = Order.objects.get(pk=self.order.pk)
        item = order.items.get()
        self.assertEqual((order.total_amount, order.status, order.tracking_code),
                         (before.total_amount, Status.COMPLETED, before.tracking_code))
        self.assertEqual((item.page_count, item.copies, item.subtotal), (3, 2, Decimal("12.00")))
        self.assertEqual(order.status_logs.count(), logs + 1)
        last = order.status_logs.last()
        self.assertEqual((last.previous_status, last.new_status, last.changed_by), (Status.COMPLETED, Status.COMPLETED, self.student))

    def test_cancelled_order_can_be_cleared(self):
        self.finish(self.order, Status.CANCELLED)
        self.assertEqual(services.delete_order_files(self.order.pk, self.student), 1)

    def test_admin_can_delete(self):
        self.finish(self.order)
        self.assertEqual(services.delete_order_files(self.order.pk, self.admin), 1)

    def test_active_order_is_rejected(self):
        for status in (None, Status.PRINTING, Status.READY):
            if status:
                services.transition_status(self.order.pk, status, self.operator)
            with self.subTest(status=status), self.assertRaises(ValidationError):
                services.delete_order_files(self.order.pk, self.student)
        self.assertTrue(self.file_exists())

    def test_other_student_and_operator_are_rejected(self):
        self.finish(self.order)
        for user in (self.other, self.operator):
            with self.subTest(user=user.email), self.assertRaises(PermissionDenied):
                services.delete_order_files(self.order.pk, user)
        self.assertTrue(self.file_exists())

    def test_second_delete_is_rejected(self):
        self.finish(self.order)
        services.delete_order_files(self.order.pk, self.student)
        with self.assertRaises(ValidationError):
            services.delete_order_files(self.order.pk, self.student)
        self.assertEqual(self.order.status_logs.filter(previous_status=Status.COMPLETED,
                                                       new_status=Status.COMPLETED).count(), 1)

    def test_storage_failure_changes_nothing(self):
        self.finish(self.order)
        logs = self.order.status_logs.count()
        with patch("orders.services.storage.delete_files", return_value=False):
            with self.assertRaises(ValidationError):
                services.delete_order_files(self.order.pk, self.student)
        item = self.order.items.get()
        self.assertEqual(item.file_name, "thesis.pdf")
        self.assertNotEqual(item.file_url, "")
        self.assertEqual(self.order.status_logs.count(), logs)
        self.assertTrue(self.file_exists())

    def test_other_orders_files_are_untouched(self):
        mine, theirs = self.order, self.make_order(self.other, "theirs.pdf")
        self.finish(mine)
        services.delete_order_files(mine.pk, self.student)
        self.assertTrue(self.file_exists(theirs))
        self.assertEqual(theirs.items.get().file_name, "theirs.pdf")

    # --- views
    def test_login_required(self):
        resp = self.client.post(self.url())
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp.url.startswith(reverse("accounts:login")))

    def test_get_is_not_allowed(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(self.url()).status_code, 405)

    def test_owner_deletes_through_the_view(self):
        self.finish(self.order)
        self.client.force_login(self.student)
        resp = self.client.post(self.url(), follow=True)
        self.assertContains(resp, "were deleted")
        self.assertContains(resp, "File removed")
        self.assertNotContains(resp, "thesis.pdf")
        self.assertFalse(self.order.items.exclude(file_url="").exists())

    def test_other_student_gets_not_found(self):
        self.finish(self.order)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(self.url()).status_code, 404)
        self.assertTrue(self.file_exists())

    def test_operator_is_blocked(self):
        self.finish(self.order)
        self.client.force_login(self.operator)
        self.assertEqual(self.client.post(self.url()).status_code, 404)
        self.assertTrue(self.file_exists())

    def test_active_order_shows_an_error_and_keeps_the_file(self):
        self.client.force_login(self.student)
        resp = self.client.post(self.url(), follow=True)
        self.assertContains(resp, "once the order is completed or cancelled")
        self.assertTrue(self.file_exists())

    def test_unknown_order_is_a_404(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.post(reverse("orders:delete_files", args=[99999])).status_code, 404)

    def test_button_only_on_finished_orders_of_the_owner(self):
        self.client.force_login(self.student)
        page = reverse("orders:order_detail", args=[self.order.pk])
        self.assertNotContains(self.client.get(page), "Delete uploaded files")
        self.finish(self.order)
        self.assertContains(self.client.get(page), "Delete uploaded files")
        self.client.force_login(self.operator)
        self.assertNotContains(self.client.get(page), "Delete uploaded files")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(page), "Delete uploaded files")
        services.delete_order_files(self.order.pk, self.student)
        self.assertNotContains(self.client.get(page), "Delete uploaded files")

    def test_operator_cannot_download_a_deleted_file(self):
        self.finish(self.order)
        item = self.order.items.get()
        services.delete_order_files(self.order.pk, self.student)
        self.client.force_login(self.operator)
        self.assertEqual(self.client.get(reverse("orders:download_item", args=[item.pk])).status_code, 404)

    def test_history_shows_the_deletion(self):
        self.finish(self.order)
        services.delete_order_files(self.order.pk, self.student)
        self.client.force_login(self.student)
        resp = self.client.get(reverse("orders:order_detail", args=[self.order.pk]))
        self.assertContains(resp, "Files deleted (Completed order)")

    def test_deletion_does_not_count_as_a_second_completion(self):
        self.finish(self.order)
        services.delete_order_files(self.order.pk, self.student)
        self.client.force_login(self.operator)
        resp = self.client.get(reverse("operator_dashboard"))
        self.assertEqual(resp.context["completed_today"], 1)
