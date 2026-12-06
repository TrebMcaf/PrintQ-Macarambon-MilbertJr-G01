"""Email confirmation for new student accounts (BR-28). Uses only Django's signing and mail tools.

The link holds a signed, expiring token with the user's id and email. It needs no database table, and it stops
working if the email changes or after EMAIL_CONFIRM_MAX_AGE seconds.
"""
import smtplib

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.core.mail import send_mail
from django.urls import reverse

from .models import User

SALT = "printq.email-confirmation"


class LinkInvalid(Exception):
    """The link is wrong, expired, or no longer matches the account."""


def make_token(user) -> str:
    return signing.dumps({"u": user.pk, "e": user.email}, salt=SALT)


def user_for_token(token: str):
    try:
        data = signing.loads(token, salt=SALT, max_age=settings.EMAIL_CONFIRM_MAX_AGE)
    except signing.BadSignature as exc:  # includes SignatureExpired
        raise LinkInvalid from exc
    user = User.objects.filter(pk=data.get("u"), email=data.get("e")).first()
    if user is None:
        raise LinkInvalid
    return user


def link_for(request, user) -> str:
    return request.build_absolute_uri(reverse("accounts:confirm_email", args=[make_token(user)]))


def send_confirmation(request, user) -> str | None:
    """Email the link. Returns the link, or None if the mail could not be sent."""
    link = link_for(request, user)
    hours = settings.EMAIL_CONFIRM_MAX_AGE // 3600
    body = (f"Hi {user.full_name},\n\nWelcome to PrintQ. Please confirm your email address by opening this link:\n\n"
            f"{link}\n\nThe link works for {hours} hours. If you did not sign up, ignore this email.\n\nPrintQ")
    try:
        send_mail("Confirm your PrintQ account", body, settings.DEFAULT_FROM_EMAIL, [user.email])
    except (OSError, smtplib.SMTPException):
        return None
    return link


def may_resend(email: str) -> bool:
    """Allow one email per address per EMAIL_RESEND_SECONDS (also blocks mail flooding)."""
    key = "confirm-resend:" + email.strip().lower()
    return cache.add(key, 1, settings.EMAIL_RESEND_SECONDS)
