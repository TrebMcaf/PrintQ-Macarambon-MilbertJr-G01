"""deploy/build_env.py turns the PRODUCTION_ENV secret into the server's .env (used by the GitHub Actions deploy)."""
import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SCRIPT = BASE_DIR / "deploy" / "build_env.py"
spec = importlib.util.spec_from_file_location("build_env", SCRIPT)
build_env = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build_env)

GOOD = """# production settings
DATABASE_URL=postgresql://u:p%40ss@db.example.com:5432/postgres
SEED_ADMIN_EMAIL=admin@printq.test
SEED_ADMIN_PASSWORD=admin-pass
SEED_OPERATOR_EMAIL=operator@printq.test
SEED_OPERATOR_PASSWORD=op-pass
DEPLOY_DOMAIN=printq.example.com
DEPLOY_PUBLIC_PORT=49343
"""


class ParseTests(unittest.TestCase):
    def test_comments_blank_lines_export_quotes_and_crlf(self):
        text = '# c\r\n\r\nexport A=1\r\nB="two words"\r\nC=\'x\'\r\nnot a setting\r\nD=a=b\r\n'
        self.assertEqual(build_env.parse(text), {"A": "1", "B": "two words", "C": "x", "D": "a=b"})

    def test_later_line_wins(self):
        self.assertEqual(build_env.parse("A=1\nA=2\n"), {"A": "2"})

    def test_bad_key_names_are_ignored(self):
        self.assertEqual(build_env.parse("1BAD=x\nGOOD=y\n-x=z\n"), {"GOOD": "y"})

    def test_domain_is_cleaned(self):
        self.assertEqual(build_env.clean_domain(" HTTPS://Printq.Example.com/path "), "printq.example.com")


class BuildTests(unittest.TestCase):
    def build(self, text=GOOD, host="203.0.113.7"):
        return build_env.build(text, host)

    def test_deploy_only_and_local_only_keys_are_not_sent(self):
        text = GOOD + "TEST_STUDENT_PASSWORD=x\nDJANGO_SECRET_KEY=local\nPRIVATE_MEDIA_ROOT=/x\nDB_SSL_REQUIRE=0\n"
        server, domain, port = self.build(text)
        for key in ("DEPLOY_DOMAIN", "DEPLOY_PUBLIC_PORT", "TEST_STUDENT_PASSWORD", "DJANGO_SECRET_KEY",
                    "PRIVATE_MEDIA_ROOT", "DB_SSL_REQUIRE"):
            self.assertNotIn(key, server)
        self.assertEqual((domain, port), ("printq.example.com", 49343))

    def test_debug_is_forced_off(self):
        server, _, _ = self.build(GOOD + "DJANGO_DEBUG=1\n")
        self.assertEqual(server["DJANGO_DEBUG"], "0")

    def test_hosts_and_trusted_origins_are_built(self):
        server, _, _ = self.build()
        self.assertEqual(server["DJANGO_ALLOWED_HOSTS"].split(","),
                         ["203.0.113.7", "localhost", "127.0.0.1", "printq.example.com"])
        self.assertEqual(server["DJANGO_CSRF_TRUSTED_ORIGINS"].split(","),
                         ["http://203.0.113.7:49343", "https://printq.example.com"])
        self.assertEqual(server["DJANGO_BEHIND_TLS_PROXY"], "1")

    def test_existing_hosts_are_kept_without_duplicates(self):
        server, _, _ = self.build(GOOD + "DJANGO_ALLOWED_HOSTS=printq.example.com,extra.test\n")
        hosts = server["DJANGO_ALLOWED_HOSTS"].split(",")
        self.assertEqual(hosts.count("printq.example.com"), 1)
        self.assertIn("extra.test", hosts)

    def test_without_a_domain_nothing_about_tls_is_set(self):
        text = "\n".join(l for l in GOOD.splitlines() if not l.startswith("DEPLOY_"))
        server, domain, port = self.build(text)
        self.assertEqual((domain, port), ("", 0))
        self.assertNotIn("DJANGO_BEHIND_TLS_PROXY", server)
        self.assertNotIn("DJANGO_CSRF_TRUSTED_ORIGINS", server)

    def test_database_value_is_passed_through_unchanged(self):
        server, _, _ = self.build()
        self.assertEqual(server["DATABASE_URL"], "postgresql://u:p%40ss@db.example.com:5432/postgres")

    def test_required_settings_are_checked(self):
        for key in build_env.REQUIRED:
            text = "\n".join(l for l in GOOD.splitlines() if not l.startswith(key + "="))
            with self.subTest(missing=key), self.assertRaises(build_env.EnvError) as ctx:
                self.build(text)
            self.assertIn(key, str(ctx.exception))

    def test_sqlite_database_is_refused(self):
        text = GOOD.replace("postgresql://u:p%40ss@db.example.com:5432/postgres", "sqlite:///db.sqlite3")
        with self.assertRaises(build_env.EnvError):
            self.build(text)

    def test_email_settings_pass_through(self):
        server, _, _ = self.build(GOOD + "EMAIL_HOST=smtp.example.com\nEMAIL_HOST_PASSWORD=secret-pass\n")
        self.assertEqual(server["EMAIL_HOST"], "smtp.example.com")
        self.assertEqual(server["EMAIL_HOST_PASSWORD"], "secret-pass")


class CommandLineTests(unittest.TestCase):
    def run_script(self, text, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "server.env"
            dom = Path(tmp) / "domain"
            proc = subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "--ssh-host", "203.0.113.7", "--out", str(out),
                 "--domain-out", str(dom), *extra],
                input=text, capture_output=True, text=True, cwd=tmp)
            return proc, (out.read_text() if out.exists() else None), (dom.read_text() if dom.exists() else None)

    def test_writes_the_env_file_and_never_prints_values(self):
        proc, env_text, domain = self.run_script(GOOD)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("DATABASE_URL=postgresql://", env_text)
        self.assertEqual(domain, "printq.example.com")
        self.assertIn("DATABASE_URL=***", proc.stdout)
        self.assertNotIn("admin-pass", proc.stdout.replace("::add-mask::admin-pass", ""))
        self.assertIn("::add-mask::admin-pass", proc.stdout)

    def test_fails_without_writing_when_settings_are_missing(self):
        proc, env_text, _ = self.run_script("DATABASE_URL=postgresql://x@y/z\n")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing", proc.stderr)
        self.assertIsNone(env_text)


if __name__ == "__main__":
    unittest.main()
