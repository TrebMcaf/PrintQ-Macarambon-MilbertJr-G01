from datetime import datetime
from decimal import Decimal

from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from catalog.models import ColorMode, PaperSize, PrintRate, Shop
from orders import services
from orders.models import Order, Status
from orders.search import clean_date
from orders.services import ItemSpec


class CleanDateTests(SimpleTestCase):
    def test_accepts_a_date_input_and_nothing_else(self):
        self.assertEqual(clean_date(" 2026-11-30 ").isoformat(), "2026-11-30")
        for bad in ("", None, "abc", "2026-13-45", "30/11/2026", "\x00"):
            with self.subTest(bad=bad):
                self.assertIsNone(clean_date(bad))


class AllOrdersTests(TestCase):
    def setUp(self):
        Shop.objects.create(name="Shop", location="Here")
        self.rate = PrintRate.objects.create(paper_size=PaperSize.A4, color_mode=ColorMode.MONO,
                                             price_per_page=Decimal("2.00"))
        self.ana = User.objects.create_user("ana@x.test", "pw-123456", full_name="Ana Cruz")
        self.ben = User.objects.create_user("ben@x.test", "pw-123456", full_name="Ben Reyes")
        self.operator = User.objects.create_user("op@x.test", "pw-123456", full_name="Op", role=Role.OPERATOR)
        self.admin = User.objects.create_user("ad@x.test", "pw-123456", full_name="Ad", role=Role.ADMIN)
        self.pending = self.place(self.ana, "pending-file.pdf", day=(2026, 11, 20))
        self.done = self.place(self.ben, "done-file.pdf", day=(2026, 11, 10))
        for status in (Status.PRINTING, Status.READY, Status.COMPLETED):
            services.transition_status(self.done.pk, status, self.operator)
        self.cancelled = self.place(self.ana, "cancelled-file.pdf", day=(2026, 11, 1))
        services.cancel_order(self.cancelled.pk, self.ana)
        self.url = reverse("orders:all_orders")
        self.client.force_login(self.operator)

    def place(self, user, name, day):
        order = services.place_order(user, [ItemSpec(rate_id=self.rate.pk, file_name=name, file_url=f"p/{name}",
                                                     file_size_mb=Decimal("1.00"), page_count=2, copies=1)])
        placed = timezone.make_aware(datetime(*day, 12, 0))
        Order.objects.filter(pk=order.pk).update(created_at=placed)
        return order

    def codes(self, **params):
        resp = self.client.get(self.url, params)
        self.assertEqual(resp.status_code, 200)
        return [o.tracking_code for o in resp.context["page"]]

    def test_lists_every_order_including_completed_and_cancelled_newest_first(self):
        self.assertEqual(self.codes(), [self.pending.tracking_code, self.done.tracking_code,
                                        self.cancelled.tracking_code])
        resp = self.client.get(self.url)
        self.assertContains(resp, "Completed")
        self.assertContains(resp, "Cancelled")

    def test_status_filter(self):
        self.assertEqual(self.codes(status="COMPLETED"), [self.done.tracking_code])
        self.assertEqual(self.codes(status="CANCELLED"), [self.cancelled.tracking_code])
        self.assertEqual(len(self.codes(status="bogus")), 3)

    def test_search_by_code_student_and_file(self):
        self.assertEqual(self.codes(q=self.done.tracking_code), [self.done.tracking_code])
        self.assertEqual(self.codes(q="Reyes"), [self.done.tracking_code])
        self.assertEqual(self.codes(q="ana@x.test"), [self.pending.tracking_code, self.cancelled.tracking_code])
        self.assertEqual(self.codes(q="cancelled-file"), [self.cancelled.tracking_code])

    def test_date_range_is_inclusive_and_either_end_can_be_left_out(self):
        self.assertEqual(self.codes(**{"from": "2026-11-10", "to": "2026-11-20"}),
                         [self.pending.tracking_code, self.done.tracking_code])
        self.assertEqual(self.codes(**{"from": "2026-11-11"}), [self.pending.tracking_code])
        self.assertEqual(self.codes(to="2026-11-01"), [self.cancelled.tracking_code])
        self.assertEqual(self.codes(**{"from": "2026-12-01"}), [])

    def test_filters_combine(self):
        self.assertEqual(self.codes(q="Ana", status="CANCELLED", **{"from": "2026-10-01"}),
                         [self.cancelled.tracking_code])

    def test_bad_input_is_ignored_instead_of_crashing(self):
        self.assertEqual(len(self.codes(**{"from": "not-a-date", "to": "2026-99-99"})), 3)
        self.assertEqual(self.codes(q="a\x00b"), [])
        self.assertEqual(self.client.get(self.url, {"page": "nope"}).status_code, 200)
        self.assertEqual(self.client.get(self.url, {"page": "9999"}).status_code, 200)

    def test_start_after_end_shows_a_warning_and_uses_neither_date(self):
        resp = self.client.get(self.url, {"from": "2026-11-20", "to": "2026-11-01"}, follow=True)
        self.assertContains(resp, "start date is after the end date")
        self.assertEqual(len(resp.context["page"]), 3)

    def test_pages_of_25_keep_the_filters_in_their_links(self):
        for i in range(27):
            self.place(self.ana, f"bulk-{i}.pdf", day=(2026, 10, 1))
        resp = self.client.get(self.url, {"q": "Ana"})
        self.assertEqual(len(resp.context["page"]), 25)
        self.assertContains(resp, "q=Ana")
        second = self.client.get(self.url, {"q": "Ana", "page": 2})
        self.assertEqual(len(second.context["page"]), 4)  # 29 of Ana's 29 orders: 25 + 4

    def test_query_count_does_not_grow_with_the_number_of_orders(self):
        def count():
            with CaptureQueriesContext(connection) as ctx:
                self.client.get(self.url)
            return len(ctx)

        before = count()
        for i in range(8):
            self.place(self.ben, f"more-{i}.pdf", day=(2026, 11, 25))
        self.assertEqual(count(), before)

    def test_only_operators_can_open_it(self):
        for user in (self.ana, self.admin):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse("accounts:login"), resp.url)

    def test_menu_link_is_for_operators_only(self):
        self.assertContains(self.client.get(reverse("orders:queue")), f'href="{self.url}"')
        self.client.force_login(self.ana)
        self.assertNotContains(self.client.get(reverse("orders:my_orders")), f'href="{self.url}"')

    def test_empty_states(self):
        Order.objects.all().delete()
        self.assertContains(self.client.get(self.url), "No orders yet")
        self.assertContains(self.client.get(self.url, {"q": "zzz"}), "No orders match")
