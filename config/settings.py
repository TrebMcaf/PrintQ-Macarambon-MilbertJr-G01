"""PrintQ settings. Values come from environment variables (see .env.example)."""
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or "dev-insecure-change-me"
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"
if not DEBUG and not TESTING and SECRET_KEY in ("dev-insecure-change-me", "change-me", "<change-me>"):
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured("Set DJANGO_SECRET_KEY to a private value when DEBUG is off.")
ALLOWED_HOSTS = [h for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]
CSRF_TRUSTED_ORIGINS = [
    o.strip() for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()
]
# Behind an HTTPS proxy such as Cloudflare, TLS ends at the proxy and the app receives plain HTTP.
# Trust the proxy's X-Forwarded-Proto header so Django knows the original request was HTTPS.
if os.environ.get("DJANGO_BEHIND_TLS_PROXY", "0") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    USE_X_FORWARDED_HOST = False

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "catalog",
    "orders",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "catalog.context_processors.shop",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Database: PostgreSQL (Supabase or any other PostgreSQL server) when DATABASE_URL is set. When it is
# empty, PrintQ falls back to a local SQLite file, with DEBUG on or off. The deploy scripts refuse to run
# without DATABASE_URL, so the live site never starts on SQLite by accident.
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
if DATABASE_URL:
    import dj_database_url

    # SSL stays on for Supabase. Only CI's throwaway local Postgres container sets DB_SSL_REQUIRE=0.
    _ssl = os.environ.get("DB_SSL_REQUIRE", "1") != "0"
    _db = dj_database_url.parse(DATABASE_URL, conn_max_age=600, conn_health_checks=True, ssl_require=_ssl)
    if str(_db.get("PORT")) == "6543":
        # Supabase *transaction* pooler (PgBouncer): no persistent connections,
        # no server-side cursors, no prepared statements.
        _db["CONN_MAX_AGE"] = 0
        _db["DISABLE_SERVER_SIDE_CURSORS"] = True
        _db.setdefault("OPTIONS", {})["prepare_threshold"] = None
    DATABASES = {"default": _db}
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

# The test suite never touches the real (Supabase) database: it runs on a throwaway SQLite file
# unless DJANGO_TEST_DATABASE=postgres, which CI sets to also test against a PostgreSQL container.
import sys as _sys

if "test" in _sys.argv and os.environ.get("DJANGO_TEST_DATABASE", "sqlite") != "postgres":
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "accounts:login"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

import sys

if "test" in sys.argv:  # fast hashing for the test suite only
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Manila"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

# Hashed + compressed static files in production (WhiteNoise). In DEBUG keep Django's default
# storage so tests and runserver do not need collectstatic.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
        if DEBUG or TESTING
        else "whitenoise.storage.CompressedManifestStaticFilesStorage"
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

if TESTING:
    WHITENOISE_AUTOREFRESH = True  # tests do not run collectstatic

# --- PrintQ ---
MAX_UPLOAD_MB = 25  # BR-06
MAX_FILES_PER_ORDER = 5
MAX_COPIES = 100
PRIVATE_MEDIA_ROOT = Path(os.environ.get("PRIVATE_MEDIA_ROOT") or BASE_DIR / "private_uploads")  # local storage backend; never web-served
DATA_UPLOAD_MAX_MEMORY_SIZE = 26 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
SUPABASE_URL = os.environ.get("SUPABASE_URL", "")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
SUPABASE_BUCKET = os.environ.get("SUPABASE_BUCKET", "print-files")
SIGNED_URL_TTL_SECONDS = 300

# --- Email (sign-up confirmation) ---
# With EMAIL_HOST set, mail goes through that SMTP server (Gmail, Brevo, a local mail server on port 25...).
# Without it, mail is printed in the server console, so a fresh clone works without any mail account.
EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
if EMAIL_HOST:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
EMAIL_PORT = int(os.environ.get("EMAIL_PORT") or 587)
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_SSL = os.environ.get("EMAIL_USE_SSL", "0") == "1"
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "1") == "1" and not EMAIL_USE_SSL
EMAIL_TIMEOUT = 15
DEFAULT_FROM_EMAIL = os.environ.get("DEFAULT_FROM_EMAIL") or EMAIL_HOST_USER or "PrintQ <noreply@printq.local>"
# Must a new student confirm their email before logging in? Mail decides, not DEBUG: yes when EMAIL_HOST is set,
# no when it is empty (nothing could be sent, so nobody gets locked out; a warning is logged at startup).
# EMAIL_CONFIRMATION_REQUIRED=1 or 0 overrides this. The test suite turns it on only in the tests that check it.
_required = os.environ.get("EMAIL_CONFIRMATION_REQUIRED", "")
EMAIL_CONFIRMATION_REQUIRED = (_required == "1") if _required in ("0", "1") else bool(EMAIL_HOST)
if TESTING:  # a developer's .env must not change the tests; tests that need it use override_settings
    EMAIL_CONFIRMATION_REQUIRED = False
EMAIL_CONFIRM_MAX_AGE = 24 * 60 * 60  # seconds a confirmation link stays valid
EMAIL_RESEND_SECONDS = 60  # least wait between two emails to the same address
PASSWORD_RESET_TIMEOUT = 60 * 60  # seconds a "forgot password" link stays valid (Django setting)

# Bootstrap alert classes: Django "error" messages render as alert-danger.
from django.contrib.messages import constants as message_constants  # noqa: E402

MESSAGE_TAGS = {message_constants.ERROR: "danger"}
