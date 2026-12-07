from datetime import timedelta
from unittest.mock import patch

from django.core import mail, signing
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts import emailconfirm
from accounts.models import Role, User

PW = "Str0ng-pass-99"
DATA = {"email": "new@x.test", "full_name": "New Student", "phone_number": "",
        "password1": PW, "password2": PW, "accept_privacy": "on"}


@override_settings(EMAIL_CONFIRMATION_REQUIRED=True)
class EmailConfirmationTests(TestCase):
    def setUp(self):
        cache.clear()

    def signup(self, **over):
        return self.client.post(reverse("accounts:signup"), {**DATA, **over})

    def link_from_mail(self):
        body = mail.outbox[-1].body
        return next(w for w in body.split() if "/accounts/confirm/" in w)

    # --- sign up
    def test_signup_sends_an_email_and_does_not_log_in(self):
        resp = self.signup()
        self.assertRedirects(resp, reverse("accounts:confirm_sent"))
        user = User.objects.get(email="new@x.test")
        self.assertFalse(user.email_confirmed)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["new@x.test"])
        self.assertIn("/accounts/confirm/", mail.outbox[0].body)

    def test_check_your_email_page_shows_the_address(self):
        self.signup()
        self.assertContains(self.client.get(reverse("accounts:confirm_sent")), "new@x.test")

    def test_unconfirmed_account_cannot_log_in(self):
        self.signup()
        resp = self.client.post(reverse("accounts:login"), {"username": "new@x.test", "password": PW})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "confirm your email address first")
        self.assertContains(resp, "Send me a new confirmation email")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_wrong_password_does_not_reveal_that_the_account_is_unconfirmed(self):
        self.signup()
        resp = self.client.post(reverse("accounts:login"), {"username": "new@x.test", "password": "wrong-pass-1"})
        self.assertNotContains(resp, "confirm your email address first")

    # --- the email itself
    def test_email_has_a_text_part_and_an_html_part_with_the_same_link(self):
        self.signup()
        message = mail.outbox[0]
        self.assertEqual(message.subject, "Confirm your PrintQ account")
        self.assertIn("Hi New Student", message.body)
        (html, mimetype), = message.alternatives
        self.assertEqual(mimetype, "text/html")
        link = self.link_from_mail()
        self.assertIn(f'href="{link}"', html)
        self.assertIn("Confirm my email", html)
        self.assertIn("New Student", html)

    def test_html_email_escapes_the_name_and_loads_nothing_from_outside(self):
        self.signup(full_name="<script>alert(1)</script>")
        html = mail.outbox[0].alternatives[0][0]
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<img", html)
        self.assertNotIn("<link", html)

    def test_text_part_does_not_escape_the_name(self):
        self.signup(full_name="Ana & Co")
        self.assertIn("Hi Ana & Co,", mail.outbox[0].body)

    # --- the link
    def test_link_confirms_and_then_login_works(self):
        self.signup()
        resp = self.client.get(self.link_from_mail(), follow=True)
        self.assertContains(resp, "Your email is confirmed")
        self.assertTrue(User.objects.get(email="new@x.test").email_confirmed)
        resp = self.client.post(reverse("accounts:login"), {"username": "new@x.test", "password": PW}, follow=True)
        self.assertEqual(resp.redirect_chain[-1][0], reverse("student_dashboard"))

    def test_opening_the_link_twice_is_harmless(self):
        self.signup()
        link = self.link_from_mail()
        self.client.get(link)
        self.assertEqual(self.client.get(link).status_code, 302)

    def test_tampered_link_is_refused(self):
        self.signup()
        bad = self.link_from_mail()[:-4] + "xyz/"
        resp = self.client.get(bad)
        self.assertEqual(resp.status_code, 400)
        self.assertContains(resp, "not valid", status_code=400)
        self.assertFalse(User.objects.get(email="new@x.test").email_confirmed)

    def test_expired_link_is_refused(self):
        self.signup()
        user = User.objects.get(email="new@x.test")
        token = emailconfirm.make_token(user)
        with override_settings(EMAIL_CONFIRM_MAX_AGE=-1):
            resp = self.client.get(reverse("accounts:confirm_email", args=[token]))
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(User.objects.get(email="new@x.test").email_confirmed)

    def test_link_stops_working_if_the_email_changes(self):
        self.signup()
        user = User.objects.get(email="new@x.test")
        token = emailconfirm.make_token(user)
        user.email = "other@x.test"
        user.save()
        self.assertEqual(self.client.get(reverse("accounts:confirm_email", args=[token])).status_code, 400)

    def test_token_for_another_purpose_is_refused(self):
        self.signup()
        user = User.objects.get(email="new@x.test")
        token = signing.dumps({"u": user.pk, "e": user.email}, salt="something-else")
        self.assertEqual(self.client.get(reverse("accounts:confirm_email", args=[token])).status_code, 400)

    # --- resend
    def test_resend_sends_a_new_email(self):
        self.signup()
        resp = self.client.post(reverse("accounts:confirm_resend"), {"email": "new@x.test"}, follow=True)
        self.assertContains(resp, "a new email is on its way")
        self.assertEqual(len(mail.outbox), 2)

    def test_resend_is_limited_to_once_a_minute(self):
        self.signup()
        self.client.post(reverse("accounts:confirm_resend"), {"email": "new@x.test"})
        resp = self.client.post(reverse("accounts:confirm_resend"), {"email": "new@x.test"}, follow=True)
        self.assertContains(resp, "wait a minute")
        self.assertEqual(len(mail.outbox), 2)

    def test_resend_gives_the_same_answer_for_unknown_and_confirmed_addresses(self):
        User.objects.create_user("done@x.test", PW, full_name="Done")
        for email in ("nobody@x.test", "done@x.test"):
            resp = self.client.post(reverse("accounts:confirm_resend"), {"email": email}, follow=True)
            self.assertContains(resp, "a new email is on its way")
        self.assertEqual(len(mail.outbox), 0)

    def test_resend_requires_post_and_an_address(self):
        self.assertEqual(self.client.get(reverse("accounts:confirm_resend")).status_code, 405)
        resp = self.client.post(reverse("accounts:confirm_resend"), {"email": ""}, follow=True)
        self.assertContains(resp, "Enter the email address")

    def test_mail_failure_keeps_the_account_and_offers_a_retry(self):
        with patch("accounts.emailconfirm.EmailMultiAlternatives.send", side_effect=OSError("down")):
            resp = self.signup()
        self.assertRedirects(resp, reverse("accounts:confirm_sent"))
        resp = self.client.get(reverse("accounts:confirm_sent"))
        self.assertContains(resp, "Send a new confirmation email")
        self.assertTrue(User.objects.filter(email="new@x.test", email_confirmed=False).exists())

    # --- who is exempt
    def test_existing_and_staff_accounts_are_confirmed(self):
        self.assertTrue(User.objects.create_user("s@x.test", PW, full_name="S").email_confirmed)
        self.assertTrue(User.objects.create_superuser("a@x.test", PW, full_name="A").email_confirmed)

    def test_admin_created_account_is_confirmed(self):
        admin = User.objects.create_user("ad@x.test", PW, full_name="Ad", role=Role.ADMIN)
        self.client.force_login(admin)
        self.client.post(reverse("admin_user_create"), {
            "email": "op2@x.test", "full_name": "Op Two", "phone_number": "", "role": Role.OPERATOR,
            "password1": PW, "password2": PW})
        self.assertTrue(User.objects.get(email="op2@x.test").email_confirmed)

    # --- admin override
    def test_admin_can_confirm_a_students_email(self):
        self.signup()
        student = User.objects.get(email="new@x.test")
        admin = User.objects.create_user("ad@x.test", PW, full_name="Ad", role=Role.ADMIN)
        self.client.force_login(admin)
        page = reverse("admin_user_detail", args=[student.pk])
        self.assertContains(self.client.get(page), "Mark email as confirmed")
        self.client.post(reverse("admin_user_confirm_email", args=[student.pk]))
        student.refresh_from_db()
        self.assertTrue(student.email_confirmed)
        self.assertNotContains(self.client.get(page), "Mark email as confirmed")

    def test_only_an_admin_can_confirm_by_hand(self):
        self.signup()
        student = User.objects.get(email="new@x.test")
        url = reverse("admin_user_confirm_email", args=[student.pk])
        self.assertEqual(self.client.post(url).status_code, 302)  # not logged in: sent to login
        op = User.objects.create_user("op@x.test", PW, full_name="Op", role=Role.OPERATOR)
        self.client.force_login(op)
        self.assertEqual(self.client.post(url).status_code, 403)
        student.refresh_from_db()
        self.assertFalse(student.email_confirmed)


class ConfirmationSwitchTests(TestCase):
    @override_settings(EMAIL_CONFIRMATION_REQUIRED=False)
    def test_when_not_required_signup_logs_in_as_before(self):
        resp = self.client.post(reverse("accounts:signup"), DATA, follow=True)
        self.assertContains(resp, "Account created")
        self.assertTrue(User.objects.get(email="new@x.test").email_confirmed)
        self.assertEqual(len(mail.outbox), 0)

    def test_the_confirmation_link_is_never_shown_on_the_page(self):
        with override_settings(EMAIL_CONFIRMATION_REQUIRED=True):
            self.client.post(reverse("accounts:signup"), DATA)
            resp = self.client.get(reverse("accounts:confirm_sent"))
        self.assertNotContains(resp, "/accounts/confirm/e")
