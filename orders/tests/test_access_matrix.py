"""Every core page against every role, and every order URL against another student (PD3 access control)."""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from catalog.models import ColorMode, PaperSize, PrintRate, Shop
from orders import services
from orders.models import Status
from orders.services import ItemSpec
from orders.tests.utils import LocalStorageTestMixin

ROLES = ("student", "operator", "admin")


class AccessMatrixTests(LocalStorageTestMixin, TestCase):
    def setUp(self):
        super().setUp()  # local file storage: the download check must never call Supabase
        Shop.objects.create(name="Shop", location="Here")
        rate = PrintRate.objects.create(paper_size=PaperSize.A4, color_mode=ColorMode.MONO,
                                        price_per_page=Decimal("2.00"))
        self.users = {
            "student": User.objects.create_user("m-s1@x.test", "pw-123456", full_name="Owner"),
            "other": User.objects.create_user("m-s2@x.test", "pw-123456", full_name="Other"),
            "operator": User.objects.create_user("m-op@x.test", "pw-123456", full_name="Op", role=Role.OPERATOR),
            "admin": User.objects.create_user("m-ad@x.test", "pw-123456", full_name="Ad", role=Role.ADMIN),
        }
        self.order = services.place_order(self.users["student"], [ItemSpec(
            rate_id=rate.pk, file_name="a.pdf", file_url="p/a.pdf",
            file_size_mb=Decimal("1.00"), page_count=3, copies=1)])

    def pages(self):
        """(URL, roles that may open it). Every other role must get 403."""
        order, user = [self.order.pk], [self.users["other"].pk]
        student, operator, admin = ("student",), ("operator",), ("admin",)
        return [
            (reverse("student_dashboard"), student),
            (reverse("orders:my_orders"), student),
            (reverse("orders:new_order"), student),
            (reverse("orders:confirm_order"), student),
            (reverse("orders:edit_notes", args=order), student),
            (reverse("operator_dashboard"), operator),
            (reverse("orders:queue"), operator),
            (reverse("orders:all_orders"), operator),
            (reverse("orders:scan"), operator),
            (reverse("orders:scan_lookup"), operator),
            (reverse("orders:download_item", args=[self.order.items.get().pk]), operator),
            (reverse("orders:live"), ("student", "operator")),
            (reverse("admin_dashboard"), admin),
            (reverse("admin_users"), admin),
            (reverse("admin_user_create"), admin),
            (reverse("admin_user_detail", args=user), admin),
            (reverse("admin_user_edit", args=user), admin),
            (reverse("admin_user_password", args=user), admin),
            (reverse("admin_students"), admin),
            (reverse("admin_student_detail", args=user), admin),
            (reverse("admin_operators"), admin),
            (reverse("admin_shop"), admin),
            (reverse("orders:order_detail", args=order), ROLES),
            (reverse("orders:track"), ROLES),
            (reverse("accounts:profile"), ROLES),
            (reverse("accounts:profile_edit"), ROLES),
            (reverse("accounts:password_change"), ROLES),
        ]

    def post_actions(self):
        order = [self.order.pk]
        return [
            (reverse("orders:cancel", args=order), "student"),
            (reverse("orders:advance", args=order), "operator"),
            (reverse("orders:shop_status"), "operator"),
            (reverse("admin_toggle_active", args=[self.users["other"].pk]), "admin"),
        ]

    def test_anonymous_is_sent_to_login(self):
        login = reverse("accounts:login")
        for url, _ in self.pages():
            with self.subTest(url=url):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 302)
                self.assertTrue(resp.url.startswith(login), resp.url)

    def test_each_role_opens_only_its_own_pages(self):
        for role in ROLES:
            self.client.force_login(self.users[role])
            for url, allowed in self.pages():
                with self.subTest(role=role, url=url):
                    status = self.client.get(url).status_code
                    if role in allowed:
                        self.assertNotIn(status, (403, 500))
                    else:
                        self.assertEqual(status, 403)

    def test_post_actions_refuse_get(self):
        for url, role in self.post_actions():
            self.client.force_login(self.users[role])
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 405)

    def test_wrong_role_or_visitor_cannot_post(self):
        for url, owner_role in self.post_actions():
            with self.subTest(url=url, role="visitor"):
                self.client.logout()
                self.assertEqual(self.client.post(url).status_code, 302)
            for role in ROLES:
                if role != owner_role:
                    self.client.force_login(self.users[role])
                    with self.subTest(url=url, role=role):
                        self.assertEqual(self.client.post(url).status_code, 403)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Status.PENDING)

    def test_another_student_cannot_touch_the_order(self):
        order = [self.order.pk]
        self.client.force_login(self.users["other"])
        self.assertEqual(self.client.get(reverse("orders:order_detail", args=order)).status_code, 404)
        self.assertEqual(self.client.get(reverse("orders:edit_notes", args=order)).status_code, 404)
        self.assertEqual(self.client.post(reverse("orders:edit_notes", args=order), {"notes": "x"}).status_code, 404)
        self.assertEqual(self.client.post(reverse("orders:cancel", args=order)).status_code, 404)
        resp = self.client.get(reverse("orders:track"), {"code": self.order.tracking_code})
        self.assertContains(resp, "Order not found")
        self.order.refresh_from_db()
        self.assertEqual((self.order.status, self.order.notes), (Status.PENDING, None))
