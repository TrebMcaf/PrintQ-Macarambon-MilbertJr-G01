"""Turns the PRODUCTION_ENV secret (the text of a .env file) into the .env that is sent to the server.

Used by the GitHub Actions deploy (deploy/ci_deploy.sh). It holds no secrets itself. It does the same job as
the .env handling in deploy.ps1:

  * reads KEY=VALUE lines (comments, blank lines, "export " and Windows line endings are fine)
  * DEPLOY_DOMAIN and DEPLOY_PUBLIC_PORT are deploy settings, not app settings: they are used to build the
    allowed hosts and trusted origins and are never sent as they are
  * local-only keys are dropped, and DJANGO_DEBUG is forced to 0
  * refuses to continue without the settings the live site needs

Usage: python deploy/build_env.py --ssh-host HOST --out server.env < env_text    (or --env-file F instead of stdin)
The settings are written to --out only. The log gets a masked summary and "::add-mask::" lines for GitHub Actions,
never a value.
"""
import argparse
import re
import sys

DROP_KEYS = {"TEST_STUDENT_EMAIL", "TEST_STUDENT_PASSWORD", "PRIVATE_MEDIA_ROOT", "DB_SSL_REQUIRE",
             "DJANGO_SECRET_KEY"}
DEPLOY_ONLY = {"DEPLOY_DOMAIN", "DEPLOY_PUBLIC_PORT"}
REQUIRED = ("DATABASE_URL", "SEED_ADMIN_EMAIL", "SEED_ADMIN_PASSWORD", "SEED_OPERATOR_EMAIL",
            "SEED_OPERATOR_PASSWORD")
KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class EnvError(Exception):
    pass


def parse(text: str) -> dict:
    """KEY=VALUE lines into an ordered dict. Later lines win. Surrounding quotes on a value are removed."""
    out = {}
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not KEY_RE.match(key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def merge_list(existing: str, extra: list) -> str:
    out = []
    for item in [*(existing or "").split(","), *extra]:
        item = item.strip()
        if item and item not in out:
            out.append(item)
    return ",".join(out)


def clean_domain(raw: str) -> str:
    d = (raw or "").strip().lower()
    d = re.sub(r"^https?://", "", d)
    return re.sub(r"/.*$", "", d)


def build(text: str, ssh_host: str):
    """Returns (server_env: dict, deploy_domain: str, public_port: int)."""
    env = parse(text)
    domain = clean_domain(env.get("DEPLOY_DOMAIN", ""))
    port_raw = env.get("DEPLOY_PUBLIC_PORT", "").strip()
    public_port = int(port_raw) if port_raw.isdigit() else 0

    missing = [k for k in REQUIRED if not env.get(k, "").strip()]
    if missing:
        raise EnvError("PRODUCTION_ENV is missing: " + ", ".join(missing))
    if not re.match(r"^postgres(ql)?(\+\w+)?://", env["DATABASE_URL"].strip()):
        raise EnvError("DATABASE_URL must be a PostgreSQL address. The live site must not fall back to SQLite.")

    server = {k: v for k, v in env.items() if k not in DROP_KEYS and k not in DEPLOY_ONLY}
    server["DJANGO_DEBUG"] = "0"
    hosts = merge_list(server.get("DJANGO_ALLOWED_HOSTS", ""), [ssh_host, "localhost", "127.0.0.1"])
    csrf = server.get("DJANGO_CSRF_TRUSTED_ORIGINS", "")
    if public_port:
        csrf = merge_list(csrf, [f"http://{ssh_host}:{public_port}"])
    if domain:
        hosts = merge_list(hosts, [domain])
        csrf = merge_list(csrf, [f"https://{domain}"])
        server["DJANGO_BEHIND_TLS_PROXY"] = "1"
    server["DJANGO_ALLOWED_HOSTS"] = hosts
    if csrf:
        server["DJANGO_CSRF_TRUSTED_ORIGINS"] = csrf
    return server, domain, public_port


def render(server: dict) -> str:
    return "".join(f"{k}={v}\n" for k, v in server.items())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ssh-host", required=True, help="server address, added to the allowed hosts")
    ap.add_argument("--env-file", help="read the env text from this file instead of stdin")
    ap.add_argument("--out", required=True, help="write the server .env here")
    ap.add_argument("--domain-out", help="write the cleaned DEPLOY_DOMAIN to this file")
    args = ap.parse_args(argv)

    text = open(args.env_file, encoding="utf-8").read() if args.env_file else sys.stdin.read()
    try:
        server, domain, public_port = build(text, args.ssh_host.strip())
    except EnvError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    # Hide every value in the job log (GitHub also masks the secret itself; this covers each line of it).
    for value in server.values():
        if len(value) >= 4 and "\n" not in value:
            print(f"::add-mask::{value}")
    print("Settings to send (values hidden): " + ", ".join(f"{k}=***" for k in server))
    if domain:
        print(f"Domain: {domain}")
    if public_port:
        print(f"Public port: {public_port}")
    if args.domain_out:
        with open(args.domain_out, "w", encoding="utf-8") as f:
            f.write(domain)
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        f.write(render(server))
    return 0


if __name__ == "__main__":
    sys.exit(main())
