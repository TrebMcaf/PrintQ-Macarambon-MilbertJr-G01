from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from catalog.models import Shop

PW = "Str0ng-pass-99"


class PrivacyContactTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Campus Print Shop", location="Main Building, Ground Floor")
        self.admin = User.objects.create_user("ad@x.test", PW, full_name="Ad", role=Role.ADMIN)
        self.url = reverse("accounts:privacy")

    def shop_post(self, **over):
        data = {"section": "shop", "name": "Campus Print Shop", "location": "Main Building, Ground Floor",
                "contact_email": "", "contact_phone": "", "is_active": "on", **over}
        return self.client.post(reverse("admin_shop"), data)

    def test_the_new_field_is_empty_by_default(self):
        self.assertEqual(Shop.objects.get().contact_email, "")

    def test_without_a_contact_the_notice_points_to_the_shop_staff_and_invents_nothing(self):
        html = self.client.get(self.url).content.decode()
        self.assertIn("ask the staff at", html)
        self.assertIn("Campus Print Shop", html)
        self.assertNotIn("mailto:", html)
        self.assertNotIn("tel:", html.split("Contact</h2>")[1])

    def test_admin_can_set_the_email_and_phone_and_the_notice_shows_both(self):
        self.client.force_login(self.admin)
        self.shop_post(contact_email="privacy@printq.example", contact_phone="0917 123 4567")
        self.client.logout()
        html = self.client.get(self.url).content.decode()
        self.assertIn('href="mailto:privacy@printq.example"', html)
        self.assertIn("0917 123 4567", html)
        self.assertNotIn("ask the staff at", html)

    def test_email_alone_is_enough(self):
        self.client.force_login(self.admin)
        self.shop_post(contact_email="privacy@printq.example")
        self.client.logout()
        html = self.client.get(self.url).content.decode()
        self.assertIn("mailto:privacy@printq.example", html)
        self.assertNotIn("Phone:", html)

    def test_phone_alone_is_enough(self):
        self.client.force_login(self.admin)
        self.shop_post(contact_phone="0917 123 4567")
        self.client.logout()
        html = self.client.get(self.url).content.decode()
        self.assertIn("Phone:", html)
        self.assertNotIn("Email:", html)

    def test_an_invalid_email_is_refused_and_nothing_is_saved(self):
        self.client.force_login(self.admin)
        resp = self.shop_post(contact_email="not-an-email")
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Enter a valid email address")
        self.assertEqual(Shop.objects.get().contact_email, "")

    def test_the_email_is_escaped_on_the_page(self):
        Shop.objects.update(contact_email='a"b@x.test')
        html = self.client.get(self.url).content.decode()
        self.assertNotIn('mailto:a"b@x.test', html)

    def test_the_admin_form_labels_the_field(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("admin_shop")), "Contact email")

    def test_only_an_admin_can_change_it(self):
        op = User.objects.create_user("op@x.test", PW, full_name="Op", role=Role.OPERATOR)
        self.client.force_login(op)
        self.assertEqual(self.client.post(reverse("admin_shop"), {"section": "shop", "contact_email": "x@y.test"}).status_code, 403)
        self.assertEqual(Shop.objects.get().contact_email, "")

    def test_the_notice_no_longer_makes_claims_the_app_cannot_back_up(self):
        html = self.client.get(self.url).content.decode()
        self.assertNotIn("We do not sell or share your data", html)
        self.assertNotIn("only to print your order", html)
