"""The settings choose the database and refuse an unsafe start, with DEBUG on or off."""
import os
import subprocess
import sys
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SHOW_ENGINE = (
    "import django; django.setup(); from django.conf import settings; "
    "print(settings.DATABASES['default']['ENGINE'].rsplit('.', 1)[-1])"
)


def load_settings(**env):
    """Start a fresh Python with exactly these variables and return the finished process.

    DATABASE_URL is always passed (empty counts), so a .env file on this computer cannot change the result.
    """
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "SUPABASE_", "DATABASE_", "DB_"))}
    clean.update(DJANGO_SETTINGS_MODULE="config.settings", **env)
    return subprocess.run([sys.executable, "-W", "ignore", "-c", SHOW_ENGINE], cwd=BASE_DIR, env=clean,
                          capture_output=True, text=True)


class SettingsTests(unittest.TestCase):
    KEY = "a-private-key-for-this-test-only"

    def engine(self, debug, url):
        result = load_settings(DJANGO_DEBUG=debug, DJANGO_SECRET_KEY=self.KEY, DATABASE_URL=url)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_empty_database_url_falls_back_to_sqlite_with_debug_on_and_off(self):
        for debug in ("1", "0"):
            with self.subTest(debug=debug):
                self.assertEqual(self.engine(debug, ""), "sqlite3")

    def test_database_url_selects_postgresql_with_debug_on_and_off(self):
        for debug in ("1", "0"):
            with self.subTest(debug=debug):
                self.assertEqual(self.engine(debug, "postgresql://user:pw@localhost:5432/db"), "postgresql")

    def test_debug_off_still_needs_a_private_secret_key(self):
        for key in ("", "change-me", "<change-me>"):  # empty, and the placeholders from .env.example
            with self.subTest(key=key):
                result = load_settings(DJANGO_DEBUG="0", DJANGO_SECRET_KEY=key, DATABASE_URL="")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Set DJANGO_SECRET_KEY", result.stderr)
