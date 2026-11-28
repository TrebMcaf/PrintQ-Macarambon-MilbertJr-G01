"""PD3 hardening: at least one test for every fix."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from catalog.models import ColorMode, PaperSize, PrintRate, Shop
from orders import services
from orders.models import PendingUpload
from orders.tests.utils import LocalStorageTestMixin, make_pdf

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
