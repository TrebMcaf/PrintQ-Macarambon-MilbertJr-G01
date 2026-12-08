import io
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts import services
from accounts.models import Role, User
from catalog.models import ColorMode, PaperSize, PrintRate, Shop
from orders import services as order_services
from orders import storage
from orders.models import Order, OrderStatusLog, PendingUpload, Status
from orders.services import ItemSpec
from orders.tests.utils import LocalStorageTestMixin, make_pdf

PW = "pw-123456"


class AnonymizeTests(LocalStorageTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        Shop.objects.create(name="Shop", location="Here")
        self.rate = PrintRate.objects.create(paper_size=PaperSize.A4, color_mode=ColorMode.MONO,
                                             price_per_page=Decimal("2.00"))
        self.student = User.objects.create_user("stu@x.test", PW, full_name="Stu Dent", phone_number="09171234567")
        self.operator = User.objects.create_user("op@x.test", PW, full_name="Op Erator", role=Role.OPERATOR)
        self.admin = User.objects.create_user("ad@x.test", PW, full_name="Ad Min", role=Role.ADMIN)
        self.admin2 = User.objects.create_user("ad2@x.test", PW, full_name="Ad Two", role=Role.ADMIN)

    # --- helpers
    def make_order(self, user, notes="call me on 0917"):
        path = storage.build_object_path(user.pk)
        storage.upload_file(io.BytesIO(make_pdf(2)), path)
        order = order_services.place_order(user, [ItemSpec(
            rate_id=self.rate.pk, file_name="my-name-thesis.pdf", file_url=path,
            file_size_mb=Decimal("1.00"), page_count=2, copies=1)])
        if notes:
            order_services.update_notes(order.pk, user, notes)
        return Order.objects.get(pk=order.pk)

    def finish(self, order):
        for s in (Status.PRINTING, Status.READY, Status.COMPLETED):
            order_services.transition_status(order.pk, s, self.operator)

    def anonymize(self, target=None, actor=None):
        return services.anonymize_account(actor or self.admin, (target or self.student).pk)

    # --- the service
    def test_removes_personal_details_and_keeps_the_orders(self):
        done = self.make_order(self.student)
        self.finish(done)
        cancelled = self.make_order(self.student)
        order_services.cancel_order(cancelled.pk, self.student)
        before = {o.pk: (o.tracking_code, o.status, o.total_amount) for o in Order.objects.filter(user=self.student)}
        logs_before = OrderStatusLog.objects.filter(order__user=self.student).count()
        file_path = self.media_root / done.items.get().file_url

        user = self.anonymize()

        user.refresh_from_db()
        self.assertEqual(user.full_name, "Deleted user")
        self.assertEqual(user.email, f"deleted-{user.pk}@anonymized.invalid")
        self.assertIsNone(user.phone_number)
        self.assertFalse(user.is_active)
        self.assertFalse(user.has_usable_password())
        self.assertTrue(services.is_anonymized(user))
        # orders, totals and history are kept
        after = {o.pk: (o.tracking_code, o.status, o.total_amount) for o in Order.objects.filter(user=user)}
        self.assertEqual(before, after)
        self.assertGreaterEqual(OrderStatusLog.objects.filter(order__user=user).count(), logs_before)
        # files and notes are gone
        self.assertFalse(file_path.exists())
        for order in Order.objects.filter(user=user):
            self.assertIsNone(order.notes)
            item = order.items.get()
            self.assertEqual(item.file_name, order_services.REMOVED_FILE_NAME)
            self.assertEqual(item.file_url, "")

    def test_cannot_log_in_afterwards(self):
        self.anonymize()
        self.assertFalse(self.client.login(username="stu@x.test", password=PW))

    def test_blocked_while_the_account_has_active_orders(self):
        order = self.make_order(self.student)
        with self.assertRaisesMessage(ValidationError, "1 active order"):
            self.anonymize()
        self.student.refresh_from_db()
        self.assertEqual(self.student.full_name, "Stu Dent")
        self.assertTrue(self.student.is_active)
        self.assertTrue((self.media_root / order.items.get().file_url).exists())
        # once the order is finished the account can be anonymized
        self.finish(order)
        self.anonymize()

    def test_pending_uploads_are_deleted(self):
        path = storage.build_object_path(self.student.pk)
        storage.upload_file(io.BytesIO(make_pdf(1)), path)
        order_services.record_upload(self.student, path)
        self.anonymize()
        self.assertFalse(PendingUpload.objects.filter(file_url=path).exists())
        self.assertFalse((self.media_root / path).exists())

    def test_storage_failure_changes_nothing_and_can_be_retried(self):
        order = self.make_order(self.student)
        self.finish(order)
        with patch("orders.storage.delete_files", return_value=False):
            with self.assertRaises(ValidationError):
                self.anonymize()
        self.student.refresh_from_db()
        self.assertEqual(self.student.full_name, "Stu Dent")
        self.assertTrue(self.student.is_active)
        self.anonymize()  # works on the retry
        self.student.refresh_from_db()
        self.assertEqual(self.student.full_name, "Deleted user")

    def test_operator_can_be_anonymized_and_status_history_stays(self):
        order = self.make_order(self.student)
        self.finish(order)
        logs = OrderStatusLog.objects.filter(changed_by=self.operator).count()
        self.assertGreater(logs, 0)
        self.anonymize(target=self.operator)
        self.operator.refresh_from_db()
        self.assertEqual(self.operator.full_name, "Deleted user")
        self.assertEqual(OrderStatusLog.objects.filter(changed_by=self.operator).count(), logs)

    def test_refuses_self_admin_superuser_and_repeat(self):
        with self.assertRaisesMessage(ValidationError, "your own account"):
            self.anonymize(target=self.admin)
        with self.assertRaisesMessage(ValidationError, "Admin accounts"):
            self.anonymize(target=self.admin2)
        root = User.objects.create_superuser("root@x.test", PW, full_name="Root")
        with self.assertRaises(ValidationError):
            self.anonymize(target=root)
        self.anonymize()
        with self.assertRaisesMessage(ValidationError, "already anonymized"):
            self.anonymize()

    def test_anonymized_account_cannot_be_changed_or_reactivated(self):
        self.anonymize()
        with self.assertRaises(ValidationError):
            services.apply_account_change(self.admin, self.student.pk, is_active=True)
        with self.assertRaises(ValidationError):
            services.apply_account_change(self.admin, self.student.pk, is_active=False, full_name="Someone")


class AnonymizeViewTests(LocalStorageTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        Shop.objects.create(name="Shop", location="Here")
        self.rate = PrintRate.objects.create(paper_size=PaperSize.A4, color_mode=ColorMode.MONO,
                                             price_per_page=Decimal("2.00"))
        self.student = User.objects.create_user("stu@x.test", PW, full_name="Stu Dent", phone_number="09171234567")
        self.operator = User.objects.create_user("op@x.test", PW, full_name="Op", role=Role.OPERATOR)
        self.admin = User.objects.create_user("ad@x.test", PW, full_name="Ad", role=Role.ADMIN)
        self.url = reverse("admin_user_anonymize", args=[self.student.pk])
        self.detail = reverse("admin_user_detail", args=[self.student.pk])

    def post(self, confirm):
        return self.client.post(self.url, {"confirm": confirm})

    def test_admin_with_the_right_email_anonymizes(self):
        self.client.force_login(self.admin)
        resp = self.post("  STU@x.test ")  # case and spaces do not matter
        self.assertRedirects(resp, self.detail)
        self.student.refresh_from_db()
        self.assertEqual(self.student.full_name, "Deleted user")
        page = self.client.get(self.detail)
        self.assertContains(page, "Anonymized")
        self.assertContains(page, "permanently removed")
        self.assertNotContains(page, "Edit account")
        self.assertNotContains(page, "Anonymize account")

    def test_wrong_confirmation_changes_nothing(self):
        self.client.force_login(self.admin)
        for text in ("", "wrong@x.test", "Stu Dent"):
            resp = self.post(text)
            self.assertRedirects(resp, self.detail)
        self.student.refresh_from_db()
        self.assertEqual(self.student.full_name, "Stu Dent")
        self.assertTrue(self.student.is_active)

    def test_only_admins_and_only_post(self):
        for user in (self.operator, self.student):
            self.client.force_login(user)
            self.assertEqual(self.post("stu@x.test").status_code, 403)
        self.client.logout()
        self.assertEqual(self.post("stu@x.test").status_code, 302)  # sent to log in
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.student.refresh_from_db()
        self.assertEqual(self.student.full_name, "Stu Dent")

    def test_blocked_with_an_active_order_shows_the_reason(self):
        path = storage.build_object_path(self.student.pk)
        storage.upload_file(io.BytesIO(make_pdf(1)), path)
        order_services.place_order(self.student, [ItemSpec(
            rate_id=self.rate.pk, file_name="a.pdf", file_url=path,
            file_size_mb=Decimal("1.00"), page_count=1, copies=1)])
        self.client.force_login(self.admin)
        page = self.client.get(self.detail)
        self.assertContains(page, "Remove personal data")
        self.assertContains(page, "1 active order")
        self.assertNotContains(page, "anonymizeForm")  # no modal while blocked
        resp = self.client.post(self.url, {"confirm": "stu@x.test"}, follow=True)
        self.assertContains(resp, "active order")
        self.student.refresh_from_db()
        self.assertEqual(self.student.full_name, "Stu Dent")

    def test_ready_page_has_the_warning_modal(self):
        self.client.force_login(self.admin)
        page = self.client.get(self.detail)
        self.assertContains(page, 'id="anonymizeModal"')
        self.assertContains(page, "This cannot be undone.")
        self.assertContains(page, "stu@x.test")  # the email the admin has to type

    def test_section_is_not_offered_for_yourself_or_another_admin(self):
        other = User.objects.create_user("ad2@x.test", PW, full_name="Ad Two", role=Role.ADMIN)
        self.client.force_login(self.admin)
        for target in (self.admin, other):
            page = self.client.get(reverse("admin_user_detail", args=[target.pk]))
            self.assertNotContains(page, "Remove personal data")

    def test_anonymized_account_pages_are_closed(self):
        self.client.force_login(self.admin)
        self.post("stu@x.test")
        resp = self.client.get(reverse("admin_user_password", args=[self.student.pk]))
        self.assertRedirects(resp, self.detail)
        resp = self.client.post(reverse("admin_toggle_active", args=[self.student.pk]), {"next": self.detail})
        self.assertRedirects(resp, self.detail)
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)
        edit = self.client.post(reverse("admin_user_edit", args=[self.student.pk]), {
            "email": "back@x.test", "full_name": "Back", "role": Role.STUDENT, "phone_number": "", "is_active": "on"})
        self.assertEqual(edit.status_code, 200)  # the form is shown again with an error
        self.student.refresh_from_db()
        self.assertEqual(self.student.full_name, "Deleted user")
        self.assertFalse(self.student.is_active)
