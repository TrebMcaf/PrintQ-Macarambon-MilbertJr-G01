import logging

from django.apps import AppConfig
from django.conf import settings

logger = logging.getLogger(__name__)


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        if settings.TESTING:
            return
        if not settings.EMAIL_HOST and not settings.EMAIL_CONFIRMATION_REQUIRED:
            logger.warning("EMAIL_HOST is not set, so no email can be sent. New students are NOT asked to confirm "
                           "their email. Set EMAIL_HOST (see .env.example) to turn email confirmation on.")
        elif not settings.EMAIL_HOST:
            logger.warning("EMAIL_CONFIRMATION_REQUIRED=1 but EMAIL_HOST is not set: confirmation emails are only "
                           "printed in this console, so students cannot confirm. Use the admin button "
                           "'Mark email as confirmed', or set EMAIL_HOST.")
