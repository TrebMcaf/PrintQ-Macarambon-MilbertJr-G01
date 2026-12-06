"""PD3 hardening: at least one test for every fix."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.forms import ShopForm, SignupForm
from accounts.models import Role, User
from catalog.models import ColorMode, PaperSize, PrintRate, Shop
from orders import services
from orders.models import Order, PendingUpload, Status
from orders.services import ItemSpec
from orders.tests.utils import LocalStorageTestMixin, make_pdf
from orders.views import DRAFT_KEY

PASSWORD = "Str0ng-pass-99"


class HardeningTests(LocalStorageTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.shop = Shop.objects.create(name="Shop", location="Here")
        self.rate = PrintRate.objects.create(paper_size=PaperSize.A4, color_mode=ColorMode.MONO,
                                             price_per_page=Decimal("2.00"))
        self.student = User.objects.create_user("h-s1@x.test", PASSWORD, full_name="S One")
        self.other = User.objects.create_user("h-s2@x.test", PASSWORD, full_name="S Two")
        self.operator = User.objects.create_user("h-op@x.test", PASSWORD, full_name="Op", role=Role.OPERATOR)
        self.admin = User.objects.create_user("h-ad@x.test", PASSWORD, full_name="Ad", role=Role.ADMIN)

    # helpers
    def upload(self):
        self.client.force_login(self.student)
        data = {"docs-TOTAL_FORMS": "5", "docs-INITIAL_FORMS": "0", "docs-MIN_NUM_FORMS": "0",
                "docs-MAX_NUM_FORMS": "5", "notes": "",
                "docs-0-file": SimpleUploadedFile("a.pdf", make_pdf(2), content_type="application/pdf"),
                "docs-0-rate": self.rate.pk, "docs-0-copies": "1", "docs-0-binding_type": "NONE"}
        self.assertRedirects(self.client.post(reverse("orders:new_order"), data), reverse("orders:confirm_order"))
        return PendingUpload.objects.latest("upload_id")

    def files(self):
        return list(self.media_root.rglob("*.pdf"))

    def make_order(self):
        return services.place_order(self.student, [ItemSpec(
            rate_id=self.rate.pk, file_name="a.pdf", file_url="p/a.pdf",
            file_size_mb=Decimal("1.00"), page_count=3, copies=1)])

    def confirm(self):
        return self.client.post(reverse("orders:confirm_order"), {"action": "confirm"})

    def rate_post(self, **over):
        data = {"section": "rates", "rates-TOTAL_FORMS": "1", "rates-INITIAL_FORMS": "1",
                "rates-MIN_NUM_FORMS": "0", "rates-MAX_NUM_FORMS": "1000", "rates-0-rate_id": self.rate.pk,
                "rates-0-price_per_page": "2.00", "rates-0-is_active": "on"}
        data.update(over)
        self.client.force_login(self.admin)
        return self.client.post(reverse("admin_shop"), data)

    def test_abandoned_upload_is_deleted(self):
        pending = self.upload()
        PendingUpload.objects.filter(pk=pending.pk).update(created_at=timezone.now() - timedelta(hours=25))
        self.assertEqual(services.purge_abandoned_uploads(), 1)
        self.assertEqual(self.files(), [])
        self.assertFalse(PendingUpload.objects.exists())

    def test_recent_upload_is_kept(self):
        self.upload()
        self.assertEqual(services.purge_abandoned_uploads(), 0)
        self.assertEqual(len(self.files()), 1)

    def test_failed_storage_delete_keeps_the_record(self):
        pending = self.upload()
        with patch("orders.services.storage.delete_files", return_value=False):
            self.assertEqual(services.discard_uploads([pending.file_url]), 0)
        self.assertTrue(PendingUpload.objects.filter(pk=pending.pk).exists())

    def test_second_confirm_creates_one_order(self):
        self.upload()
        draft = self.client.session[DRAFT_KEY]
        self.confirm()
        session = self.client.session
        session[DRAFT_KEY] = draft  # the second request read the session before the first one saved it
        session.save()
        resp = self.confirm()
        order = Order.objects.get()
        self.assertRedirects(resp, reverse("orders:order_detail", args=[order.pk]))
        self.assertEqual(len(self.files()), 1)  # the placed order keeps its file

    def test_expired_draft_asks_to_upload_again(self):
        pending = self.upload()
        services.discard_uploads([pending.file_url])
        resp = self.client.post(reverse("orders:confirm_order"), {"action": "confirm"}, follow=True)
        self.assertEqual(Order.objects.count(), 0)
        self.assertNotIn(DRAFT_KEY, self.client.session)
        self.assertContains(resp, "upload")

    def test_confirm_without_draft_explains_why(self):
        self.client.force_login(self.student)
        resp = self.client.get(reverse("orders:confirm_order"), follow=True)
        self.assertContains(resp, "no order waiting")

    def test_pages_load_the_double_submit_guard(self):
        self.assertContains(self.client.get(reverse("accounts:login")), "js/forms.js")

    def test_operator_cannot_cancel_via_advance(self):
        order = self.make_order()
        self.client.force_login(self.operator)
        self.client.post(reverse("orders:advance", args=[order.pk]), {"status": "CANCELLED"})
        order.refresh_from_db()
        self.assertEqual(order.status, Status.PENDING)
        with self.assertRaises(PermissionDenied):
            services.cancel_order(order.pk, self.admin)

    def test_track_requires_login(self):
        resp = self.client.get(reverse("orders:track"))
        self.assertRedirects(resp, f"{reverse('accounts:login')}?next={reverse('orders:track')}")

    def test_student_cannot_track_another_students_order(self):
        order = self.make_order()
        url, params = reverse("orders:track"), {"code": order.tracking_code}
        self.client.force_login(self.other)
        self.assertContains(self.client.get(url, params), "Order not found")
        self.client.force_login(self.student)
        self.assertContains(self.client.get(url, params), "Pending")
        self.client.force_login(self.operator)
        self.assertContains(self.client.get(url, params), "Open order")

    def test_unknown_url_shows_custom_404(self):
        resp = self.client.get("/no-such-page/")
        self.assertEqual(resp.status_code, 404)
        self.assertTemplateUsed(resp, "404.html")

    def test_server_error_shows_custom_500(self):
        client = Client(raise_request_exception=False)
        client.force_login(self.student)
        with patch("orders.views.search_orders", side_effect=RuntimeError("boom")), \
                self.assertLogs("django.request", "ERROR"):
            resp = client.get(reverse("orders:my_orders"))
        self.assertContains(resp, "Something went wrong", status_code=500)
        self.assertNotContains(resp, "boom", status_code=500)

    def test_wrong_role_shows_custom_403(self):
        self.client.force_login(self.student)
        resp = self.client.get(reverse("orders:queue"))
        self.assertEqual(resp.status_code, 403)
        self.assertTemplateUsed(resp, "403.html")

    def test_missing_csrf_token_shows_custom_page(self):
        client = Client(enforce_csrf_checks=True)
        resp = client.post(reverse("accounts:login"), {"username": "x", "password": "y"})
        self.assertContains(resp, "This form expired", status_code=403)

    def test_null_character_in_search_does_not_crash(self):
        for user, url, key in [
            (self.student, reverse("orders:track"), "code"),
            (self.student, reverse("orders:my_orders"), "q"),
            (self.operator, reverse("orders:queue"), "q"),
            (self.operator, reverse("operator_dashboard"), "q"),
            (self.admin, reverse("admin_users"), "q"),
        ]:
            with self.subTest(url=url):
                self.client.force_login(user)
                self.assertEqual(self.client.get(url, {key: "a\x00b"}).status_code, 200)

    def test_unsafe_next_value_does_not_crash(self):
        self.client.force_login(self.operator)
        resp = self.client.post(reverse("orders:shop_status"), {"action": "pause", "next": "999"})
        self.assertRedirects(resp, reverse("home"), fetch_redirect_response=False)
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("admin_toggle_active", args=[self.other.pk]), {"next": "999"})
        self.assertRedirects(resp, reverse("admin_users"), fetch_redirect_response=False)

    def test_duplicate_email_submitted_at_once_shows_form_error(self):
        data = {"email": "h-new@x.test", "full_name": "New", "phone_number": "",
                "password1": PASSWORD, "password2": PASSWORD, "accept_privacy": "on"}
        User.objects.create_user("h-new@x.test", PASSWORD, full_name="First")
        with patch.object(SignupForm, "clean_email", lambda self: self.cleaned_data["email"]), \
                patch.object(User, "validate_unique", lambda *a, **k: None), \
                patch.object(User, "validate_constraints", lambda *a, **k: None):
            resp = self.client.post(reverse("accounts:signup"), data)
        self.assertContains(resp, "already exists")

    def test_invalid_phone_is_rejected_everywhere(self):
        for value in ("abc!!", "-------", "123"):
            signup = SignupForm({"email": "h-p@x.test", "full_name": "P", "phone_number": value,
                                 "password1": PASSWORD, "password2": PASSWORD})
            self.assertIn("phone_number", signup.errors, value)
            shop = ShopForm({"name": "S", "location": "L", "contact_phone": value}, instance=self.shop)
            self.assertIn("contact_phone", shop.errors, value)
        self.assertTrue(ShopForm({"name": "S", "location": "L", "contact_phone": "0917 123-4567"},
                                 instance=self.shop).is_valid())

    def test_negative_price_shows_the_reason(self):
        resp = self.rate_post(**{"rates-0-price_per_page": "-5"})
        self.assertContains(resp, "greater than or equal to 0")

    def test_tampered_rate_form_creates_nothing(self):
        resp = self.rate_post(**{"rates-TOTAL_FORMS": "2", "rates-1-price_per_page": "1"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(PrintRate.objects.count(), 1)
