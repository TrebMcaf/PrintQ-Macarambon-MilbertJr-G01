from django.test import TestCase
from django.urls import reverse

from accounts.models import User

GOOD = {"email": "p@x.test", "full_name": "P Student", "phone_number": "",
        "password1": "Str0ng-pass-99", "password2": "Str0ng-pass-99"}


class PrivacyNoticeTests(TestCase):
    def test_notice_is_public(self):
        resp = self.client.get(reverse("accounts:privacy"))
        self.assertContains(resp, "Privacy Notice")
        self.assertContains(resp, "Delete uploaded files")

    def test_footer_links_to_the_notice(self):
        self.assertContains(self.client.get(reverse("accounts:login")), reverse("accounts:privacy"))

    def test_signup_shows_the_consent_checkbox_and_link(self):
        resp = self.client.get(reverse("accounts:signup"))
        self.assertContains(resp, 'name="accept_privacy"')
        self.assertContains(resp, "Read the Privacy Notice")

    def test_signup_without_consent_is_refused(self):
        resp = self.client.post(reverse("accounts:signup"), GOOD)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "You need to agree to the Privacy Notice")
        self.assertFalse(User.objects.filter(email="p@x.test").exists())

    def test_signup_with_consent_works(self):
        resp = self.client.post(reverse("accounts:signup"), {**GOOD, "accept_privacy": "on"}, follow=True)
        self.assertContains(resp, "Account created")
        self.assertTrue(User.objects.filter(email="p@x.test").exists())
