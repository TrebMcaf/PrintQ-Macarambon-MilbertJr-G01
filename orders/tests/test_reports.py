import io
from datetime import datetime, timedelta, timezone as dt_tz
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from catalog.models import ColorMode, PaperSize, PrintRate, Shop
from orders import reports, services, storage
from orders.models import OrderStatusLog, Status
from orders.services import ItemSpec

from .utils import LocalStorageTestMixin, make_pdf

PW = "pw-123456"


def utc(y, m, d, h=4, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=dt_tz.utc)


class ReportHelpers(LocalStorageTestMixin):
    """Shared set-up and helpers for the report tests."""

    def setUp(self):
        super().setUp()
        Shop.objects.create(name="Shop", location="Here")
        self.rate = PrintRate.objects.create(paper_size=PaperSize.A4, color_mode=ColorMode.MONO,
                                             price_per_page=Decimal("2.00"))
        self.student = User.objects.create_user("secret.student@x.test", PW, full_name="Zelda Secretname")
        self.operator = User.objects.create_user("op@x.test", PW, full_name="Op", role=Role.OPERATOR)
        self.admin = User.objects.create_user("ad@x.test", PW, full_name="Ad", role=Role.ADMIN)

    def order(self, pages=2, copies=1):
        path = storage.build_object_path(self.student.pk)
        storage.upload_file(io.BytesIO(make_pdf(pages)), path)
        return services.place_order(self.student, [ItemSpec(
            rate_id=self.rate.pk, file_name="a.pdf", file_url=path, file_size_mb=Decimal("1.00"),
            page_count=pages, copies=copies)])

    def complete(self, order, when):
        for s in (Status.PRINTING, Status.READY, Status.COMPLETED):
            services.transition_status(order.pk, s, self.operator)
        OrderStatusLog.objects.filter(order=order, new_status=Status.COMPLETED).update(changed_at=when)

    def cancel(self, order, when):
        services.cancel_order(order.pk, self.student)
        OrderStatusLog.objects.filter(order=order, new_status=Status.CANCELLED).update(changed_at=when)

    def rows(self, period):
        return {r["start"].isoformat(): r for r in reports.build_report(period)["rows"]}


class ReportTests(ReportHelpers, TestCase):
    # --- numbers
    def test_daily_totals_pages_revenue_and_cancelled(self):
        self.complete(self.order(pages=3, copies=2), utc(2026, 12, 8, 3))   # 6 pages, 12.00
        self.complete(self.order(pages=1, copies=1), utc(2026, 12, 8, 9))   # 1 page, 2.00
        self.complete(self.order(pages=2, copies=1), utc(2026, 12, 9, 3))   # other day
        self.cancel(self.order(), utc(2026, 12, 8, 5))
        rows = self.rows("day")
        day = rows["2026-12-08"]
        self.assertEqual((day["orders"], day["pages"], day["revenue"], day["cancelled"]),
                         (2, 7, Decimal("14.00"), 1))
        self.assertEqual((rows["2026-12-09"]["orders"], rows["2026-12-09"]["pages"]), (1, 2))
        totals = reports.build_report("day")["totals"]
        self.assertEqual((totals["orders"], totals["pages"], totals["revenue"], totals["cancelled"]),
                         (3, 9, Decimal("18.00"), 1))

    def test_counted_on_the_day_it_was_completed_not_placed(self):
        order = self.order()  # placed today
        self.complete(order, utc(2026, 1, 15, 4))
        self.assertEqual(list(self.rows("day")), ["2026-01-15"])

    def test_uses_the_shop_timezone_for_the_day(self):
        self.complete(self.order(), utc(2026, 12, 7, 16, 30))  # 00:30 on Dec 8 in Manila
        self.assertEqual(list(self.rows("day")), ["2026-12-08"])

    def test_weeks_run_monday_to_sunday(self):
        self.complete(self.order(), utc(2026, 12, 7, 4))    # Monday
        self.complete(self.order(), utc(2026, 12, 13, 4))   # Sunday, same week
        self.complete(self.order(), utc(2026, 12, 14, 4))   # next Monday
        rows = self.rows("week")
        self.assertEqual(rows["2026-12-07"]["orders"], 2)
        self.assertEqual(rows["2026-12-14"]["orders"], 1)
        self.assertEqual(rows["2026-12-07"]["label"], "Dec 7 – Dec 13, 2026")

    def test_months_and_years(self):
        self.complete(self.order(), utc(2026, 11, 30, 4))
        self.complete(self.order(), utc(2026, 12, 1, 4))
        self.complete(self.order(), utc(2025, 6, 10, 4))
        months = self.rows("month")
        self.assertEqual(months["2026-11-01"]["label"], "November 2026")
        self.assertEqual(months["2026-12-01"]["orders"], 1)
        years = self.rows("year")
        self.assertEqual((years["2026-01-01"]["orders"], years["2025-01-01"]["orders"]), (2, 1))
        self.assertEqual(years["2025-01-01"]["label"], "2025")

    def test_deleting_files_does_not_count_the_order_twice(self):
        order = self.order()
        self.complete(order, utc(2026, 12, 8, 3))
        services.delete_order_files(order.pk, self.admin)  # logs COMPLETED -> COMPLETED
        self.assertEqual(self.rows("day")["2026-12-08"]["orders"], 1)

    def test_newest_period_first_and_empty_report(self):
        self.assertEqual(reports.build_report("day")["rows"], [])
        self.complete(self.order(), utc(2026, 12, 1, 4))
        self.complete(self.order(), utc(2026, 12, 9, 4))
        self.assertEqual([r["start"].isoformat() for r in reports.build_report("day")["rows"]],
                         ["2026-12-09", "2026-12-01"])

    def test_unknown_period_falls_back_to_daily(self):
        self.assertEqual(reports.build_report("decade")["period"], "day")

    # --- the orders behind a row
    def test_detail_lists_only_the_orders_of_that_day(self):
        a = self.order(pages=3, copies=2)
        b = self.order(pages=1)
        c = self.order(pages=2)
        d = self.order()
        self.complete(a, utc(2026, 12, 8, 3))
        self.complete(b, utc(2026, 12, 8, 9))
        self.complete(c, utc(2026, 12, 9, 3))   # next day
        self.cancel(d, utc(2026, 12, 8, 5))
        detail = reports.build_detail("day", reports.parse_start("2026-12-08", "day"))
        self.assertEqual([x["code"] for x in detail["completed"]], [a.tracking_code, b.tracking_code])
        self.assertEqual([x["pages"] for x in detail["completed"]], [6, 1])
        self.assertEqual([x["code"] for x in detail["cancelled"]], [d.tracking_code])
        t = detail["totals"]
        self.assertEqual((t["orders"], t["pages"], t["revenue"], t["cancelled"]), (2, 7, Decimal("14.00"), 1))

    def test_detail_matches_the_row_for_every_period(self):
        for when in (utc(2026, 11, 30, 4), utc(2026, 12, 1, 4), utc(2026, 12, 7, 4), utc(2026, 12, 13, 4),
                     utc(2026, 12, 14, 4), utc(2025, 6, 10, 4)):
            self.complete(self.order(pages=2), when)
        for period in ("day", "week", "month", "year"):
            for row in reports.build_report(period)["rows"]:
                detail = reports.build_detail(period, row["start"])
                self.assertEqual(detail["totals"]["orders"], row["orders"], (period, row["start"]))
                self.assertEqual(detail["totals"]["pages"], row["pages"], (period, row["start"]))
                self.assertEqual(detail["totals"]["revenue"], row["revenue"], (period, row["start"]))
                self.assertEqual(detail["totals"]["cancelled"], row["cancelled"], (period, row["start"]))

    def test_period_boundaries(self):
        self.assertEqual(reports.period_end(reports.parse_start("2026-12-08", "month"), "month").isoformat(), "2027-01-01")
        self.assertEqual(reports.period_end(reports.parse_start("2026-06-15", "month"), "month").isoformat(), "2026-07-01")
        self.assertEqual(reports.period_end(reports.parse_start("2026-12-09", "week"), "week").isoformat(), "2026-12-14")
        self.assertEqual(reports.period_end(reports.parse_start("2026-12-09", "year"), "year").isoformat(), "2027-01-01")
        self.assertEqual(reports.parse_start("2026-12-09", "week").isoformat(), "2026-12-07")  # any day in the week
        self.assertIsNone(reports.parse_start("not-a-date", "day"))
        self.assertIsNone(reports.parse_start(None, "day"))

    def test_midnight_edges_use_the_shop_timezone(self):
        late = self.order()
        early = self.order()
        self.complete(late, utc(2026, 12, 7, 15, 59))   # 23:59 on Dec 7 in Manila
        self.complete(early, utc(2026, 12, 7, 16, 0))   # 00:00 on Dec 8 in Manila
        dec7 = reports.build_detail("day", reports.parse_start("2026-12-07", "day"))
        dec8 = reports.build_detail("day", reports.parse_start("2026-12-08", "day"))
        self.assertEqual([x["code"] for x in dec7["completed"]], [late.tracking_code])
        self.assertEqual([x["code"] for x in dec8["completed"]], [early.tracking_code])


class BusyPeriodTests(ReportHelpers, TestCase):
    """A period with more orders than fit on one page is split into pages; totals and the CSV count all of them."""

    def test_a_busy_day_is_paged_but_totalled_and_exported_in_full(self):
        for i in range(105):
            self.complete(self.order(pages=1), utc(2026, 12, 8, 2) + timedelta(minutes=i))
        self.client.force_login(self.operator)
        url = reverse("orders:reports")
        first = self.client.get(url, {"period": "day", "start": "2026-12-08"})
        self.assertContains(first, "105 orders completed")
        self.assertContains(first, "showing 1–50 of 105")
        self.assertContains(first, "Page 1 of 3")
        self.assertEqual(first.content.decode().count("PQ-2026-"), 50)
        last = self.client.get(url, {"period": "day", "start": "2026-12-08", "page": 3})
        self.assertContains(last, "showing 101–105 of 105")
        self.assertEqual(last.content.decode().count("PQ-2026-"), 5)
        self.assertContains(first, "start=2026-12-08&amp;page=2")  # paging keeps the period and day
        # a page number out of range shows the last page instead of failing
        self.assertContains(self.client.get(url, {"period": "day", "start": "2026-12-08", "page": 99}), "Page 3 of 3")
        # the totals row of the report and the CSV hold every order, not just one page
        self.assertEqual(self.rows("day")["2026-12-08"]["orders"], 105)
        csv_lines = self.client.get(url, {"period": "day", "start": "2026-12-08", "format": "csv"}).content.decode().strip().splitlines()
        self.assertEqual(len(csv_lines), 1 + 105)

    def test_a_small_period_has_no_pager(self):
        self.complete(self.order(), utc(2026, 12, 8, 3))
        self.client.force_login(self.operator)
        page = self.client.get(reverse("orders:reports"), {"period": "day", "start": "2026-12-08"})
        self.assertNotContains(page, "pagination")


class ReportPageTests(LocalStorageTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        Shop.objects.create(name="Shop", location="Here")
        rate = PrintRate.objects.create(paper_size=PaperSize.A4, color_mode=ColorMode.MONO,
                                        price_per_page=Decimal("2.00"))
        self.student = User.objects.create_user("secret.student@x.test", PW, full_name="Zelda Secretname")
        self.operator = User.objects.create_user("op@x.test", PW, full_name="Op", role=Role.OPERATOR)
        self.admin = User.objects.create_user("ad@x.test", PW, full_name="Ad", role=Role.ADMIN)
        path = storage.build_object_path(self.student.pk)
        storage.upload_file(io.BytesIO(make_pdf(2)), path)
        order = services.place_order(self.student, [ItemSpec(
            rate_id=rate.pk, file_name="private-name.pdf", file_url=path, file_size_mb=Decimal("1.00"),
            page_count=2, copies=3)])
        for s in (Status.PRINTING, Status.READY, Status.COMPLETED):
            services.transition_status(order.pk, s, self.operator)
        self.url = reverse("orders:reports")

    def test_operators_and_admins_can_open_it(self):
        for user in (self.operator, self.admin):
            self.client.force_login(user)
            page = self.client.get(self.url)
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, "Reports")
            self.assertContains(page, "Orders completed")
            self.assertContains(page, "₱12.00")

    def test_students_and_visitors_cannot(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_each_period_page_loads_and_marks_the_chosen_one(self):
        self.client.force_login(self.operator)
        for period, label in (("day", "Daily"), ("week", "Weekly"), ("month", "Monthly"), ("year", "Yearly")):
            page = self.client.get(self.url, {"period": period})
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, f'aria-current="page">{label}</a>')

    def test_page_and_csv_hold_no_personal_data(self):
        self.client.force_login(self.admin)
        page = self.client.get(self.url).content.decode()
        csv_text = self.client.get(self.url, {"format": "csv"}).content.decode()
        for text in (page, csv_text):
            for secret in ("Zelda", "Secretname", "secret.student", "private-name"):
                self.assertNotIn(secret, text)

    def test_csv_download(self):
        self.client.force_login(self.operator)
        resp = self.client.get(self.url, {"period": "month", "format": "csv"})
        self.assertEqual(resp["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("printq-month-report-", resp["Content-Disposition"])
        lines = resp.content.decode().strip().splitlines()
        self.assertEqual(lines[0], "Period,Period start,Orders completed,Pages printed,Revenue collected (PHP),Orders cancelled")
        self.assertTrue(lines[1].endswith(",1,6,12.00,0"))
        self.assertEqual(lines[-1], "Total,,1,6,12.00,0")

    def test_navigation_shows_the_reports_link_for_staff_only(self):
        for user, shown in ((self.operator, True), (self.admin, True), (self.student, False)):
            self.client.force_login(user)
            page = self.client.get(reverse("home"), follow=True)
            self.assertEqual(self.url in page.content.decode(), shown, user.role)

    # --- drill-down page
    def detail_url(self, period="day", start=None, **extra):
        from django.utils import timezone as tz
        start = start or tz.localdate().isoformat()
        return self.url + "?" + "&".join(f"{k}={v}" for k, v in {"period": period, "start": start, **extra}.items())

    def test_rows_link_to_their_orders(self):
        self.client.force_login(self.operator)
        page = self.client.get(self.url)
        from django.utils import timezone as tz
        self.assertContains(page, f"start={tz.localdate().isoformat()}")
        self.assertContains(page, "Select a period to see the orders behind it.")

    def test_detail_page_lists_the_order_codes_with_links(self):
        from orders.models import Order
        order = Order.objects.get()
        for user in (self.operator, self.admin):
            self.client.force_login(user)
            page = self.client.get(self.detail_url())
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, order.tracking_code)
            self.assertContains(page, reverse("orders:order_detail", args=[order.pk]))
            self.assertContains(page, "Download these orders as CSV")
            self.assertContains(page, "No orders were cancelled in this period.")
            self.assertRegex(page.content.decode(), r"[A-Z][a-z]{2} \d{1,2}, \d{4} · \d{1,2}:\d{2} [AP]M")
            self.assertNotContains(page, "&1")  # no stray date-format output

    def test_detail_for_a_quiet_period_says_so(self):
        self.client.force_login(self.operator)
        page = self.client.get(self.detail_url(period="month", start="2020-01-15"))
        self.assertContains(page, "No orders were completed in this period.")
        self.assertContains(page, "January 2020")

    def test_a_bad_start_date_falls_back_to_the_totals(self):
        self.client.force_login(self.operator)
        page = self.client.get(self.detail_url(start="nonsense"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Orders completed")

    def test_detail_csv_and_no_personal_data(self):
        from orders.models import Order
        order = Order.objects.get()
        self.client.force_login(self.admin)
        resp = self.client.get(self.detail_url(format="csv"))
        self.assertEqual(resp["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("-orders.csv", resp["Content-Disposition"])
        lines = resp.content.decode().strip().splitlines()
        self.assertEqual(lines[0], "Tracking code,Result,Date and time,Pages printed,Total (PHP)")
        self.assertTrue(lines[1].startswith(f"{order.tracking_code},Completed,"))
        self.assertTrue(lines[1].endswith(",6,12.00"))
        page = self.client.get(self.detail_url()).content.decode()
        for text in (page, resp.content.decode()):
            for secret in ("Zelda", "Secretname", "secret.student", "private-name"):
                self.assertNotIn(secret, text)

    def test_detail_is_for_staff_only(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(self.detail_url()).status_code, 403)
        self.assertEqual(self.client.get(self.detail_url(format="csv")).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.detail_url()).status_code, 302)

