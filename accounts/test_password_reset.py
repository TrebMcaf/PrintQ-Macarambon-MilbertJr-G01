import re
from unittest.mock import patch

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Role, User

OLD = "old-pass-12345"
NEW = "Brand-new-pass-77"


class PasswordResetTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user("stu@x.test", OLD, full_name="Stu Dent")
        self.url = reverse("accounts:password_reset")

    def ask(self, email="stu@x.test"):
        return self.client.post(self.url, {"email": email})

    def link(self):
        body = mail.outbox[-1].body
        return re.search(r"https?://[^\s]+/accounts/password-reset/[^\s]+", body).group(0)

    def path(self):
        return "/" + self.link().split("/", 3)[3]

    # --- asking for a link
    def test_login_page_links_to_forgot_password(self):
        self.assertContains(self.client.get(reverse("accounts:login")), self.url)

    def test_request_page_loads(self):
        resp = self.client.get(self.url)
        self.assertContains(resp, "Forgot your password?")
        self.assertContains(resp, "Send reset link")

    def test_known_email_gets_one_message_with_text_and_html(self):
        resp = self.ask()
        self.assertRedirects(resp, reverse("accounts:password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["stu@x.test"])
        self.assertEqual(message.subject, "Reset your PrintQ password")
        self.assertIn("/accounts/password-reset/", message.body)
        self.assertIn("1 hour", message.body)
        html = message.alternatives[0][0]
        self.assertIn("/accounts/password-reset/", html)
        self.assertIn("Choose a new password", html)

    def test_email_match_ignores_case(self):
        self.ask("STU@X.TEST")
        self.assertEqual(len(mail.outbox), 1)

    def test_unknown_email_gets_the_same_answer_and_no_mail(self):
        resp = self.ask("nobody@x.test")
        self.assertRedirects(resp, reverse("accounts:password_reset_done"))
        self.assertEqual(len(mail.outbox), 0)

    def test_inactive_and_unusable_password_accounts_get_no_link(self):
        self.user.is_active = False
        self.user.save()
        self.ask()
        self.assertEqual(len(mail.outbox), 0)

        self.user.is_active = True
        self.user.set_unusable_password()  # what anonymizing an account does
        self.user.save()
        cache.clear()
        self.ask()
        self.assertEqual(len(mail.outbox), 0)

    def test_second_request_within_a_minute_sends_nothing_more(self):
        self.ask()
        resp = self.ask()
        self.assertRedirects(resp, reverse("accounts:password_reset_done"))  # same answer
        self.assertEqual(len(mail.outbox), 1)

    def test_a_mail_server_failure_is_not_shown_to_the_visitor(self):
        with patch("django.core.mail.EmailMultiAlternatives.send", side_effect=OSError("no route")):
            with self.assertLogs("django.contrib.auth", "ERROR"):  # Django logs the failure itself
                resp = self.ask()
        self.assertRedirects(resp, reverse("accounts:password_reset_done"))

    def test_done_page_does_not_say_whether_the_address_exists(self):
        page = self.client.get(reverse("accounts:password_reset_done"))
        self.assertContains(page, "If that address belongs to an account")

    # --- using the link
    def test_full_flow_changes_the_password(self):
        self.ask()
        page = self.client.get(self.path(), follow=True)
        self.assertContains(page, "Choose a new password")
        form_url = page.redirect_chain[-1][0]
        resp = self.client.post(form_url, {"new_password1": NEW, "new_password2": NEW})
        self.assertRedirects(resp, reverse("accounts:password_reset_complete"))
        self.assertContains(self.client.get(reverse("accounts:password_reset_complete")), "Password changed")
        self.assertTrue(self.client.login(username="stu@x.test", password=NEW))
        self.client.logout()
        self.assertFalse(self.client.login(username="stu@x.test", password=OLD))

    def test_user_is_not_logged_in_by_resetting(self):
        self.ask()
        page = self.client.get(self.path(), follow=True)
        self.client.post(page.redirect_chain[-1][0], {"new_password1": NEW, "new_password2": NEW})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_link_works_only_once(self):
        self.ask()
        path = self.path()
        page = self.client.get(path, follow=True)
        self.client.post(page.redirect_chain[-1][0], {"new_password1": NEW, "new_password2": NEW})
        again = self.client.get(path, follow=True)
        self.assertContains(again, "This link is not valid")

    def test_weak_or_mismatched_passwords_are_refused(self):
        self.ask()
        page = self.client.get(self.path(), follow=True)
        form_url = page.redirect_chain[-1][0]
        for first, second in (("short1", "short1"), ("password123", "password123"), (NEW, NEW + "x")):
            resp = self.client.post(form_url, {"new_password1": first, "new_password2": second})
            self.assertEqual(resp.status_code, 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password(OLD))

    def test_expired_link_is_refused(self):
        self.ask()
        path = self.path()
        with override_settings(PASSWORD_RESET_TIMEOUT=-1):
            page = self.client.get(path, follow=True)
        self.assertContains(page, "This link is not valid")
        self.assertContains(page, "Send a new reset link")

    def test_a_made_up_link_is_refused(self):
        page = self.client.get(reverse("accounts:password_reset_confirm", args=["Mg", "abc-123"]), follow=True)
        self.assertContains(page, "This link is not valid")

    def test_resetting_does_not_confirm_an_unconfirmed_email(self):
        self.user.email_confirmed = False
        self.user.save()
        self.ask()
        page = self.client.get(self.path(), follow=True)
        self.client.post(page.redirect_chain[-1][0], {"new_password1": NEW, "new_password2": NEW})
        self.user.refresh_from_db()
        self.assertFalse(self.user.email_confirmed)

    def test_reset_works_for_operators_and_admins_too(self):
        op = User.objects.create_user("op@x.test", OLD, full_name="Op", role=Role.OPERATOR)
        self.ask("op@x.test")
        self.assertEqual(mail.outbox[-1].to, [op.email])
