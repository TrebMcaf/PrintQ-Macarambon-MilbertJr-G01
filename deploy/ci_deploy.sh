#!/usr/bin/env bash
# Deploys the checked-out commit to the server over SSH. Runs on the GitHub Actions runner (see
# .github/workflows/deploy.yml). It contains no secrets: everything private comes in through the environment.
#
# Required environment (GitHub Environment "production", see deploy/DEPLOY.md):
#   PRODUCTION_ENV   the text of the production .env file (secret)
#   SSH_HOST         server address
#   SSH_USER         server user (default root)
#   SSH_PORT         ssh port (default 22)
#   SSH_PRIVATE_KEY  private key for SSH_USER (secret)
#   SSH_KNOWN_HOSTS  optional: the server's host key line(s). Without it the key is read with ssh-keyscan.
#   APP_PORT         optional: port gunicorn listens on (default 8010)
set -euo pipefail

: "${PRODUCTION_ENV:?PRODUCTION_ENV is not set. Add the production .env text as an environment secret.}"
: "${SSH_HOST:?SSH_HOST is not set}"
: "${SSH_PRIVATE_KEY:?SSH_PRIVATE_KEY is not set}"
SSH_USER="${SSH_USER:-root}"
SSH_PORT="${SSH_PORT:-22}"
APP_PORT="${APP_PORT:-8010}"
REMOTE_BASE="/root/services/printq"

if ! [[ "$SSH_PORT" =~ ^[0-9]+$ ]]; then echo "SSH_PORT must be a number" >&2; exit 1; fi
if ! [[ "$APP_PORT" =~ ^[0-9]+$ ]]; then echo "APP_PORT must be a number" >&2; exit 1; fi
if ! [[ "$SSH_HOST" =~ ^[A-Za-z0-9._:-]+$ ]]; then echo "SSH_HOST has unexpected characters" >&2; exit 1; fi
if ! [[ "$SSH_USER" =~ ^[a-z_][a-z0-9_-]*$ ]]; then echo "SSH_USER has unexpected characters" >&2; exit 1; fi

step() { echo; echo "==> $*"; }

WORK="$(mktemp -d)"
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT
umask 077

# 1 -------------------------------------------------------------------------
step "Build the server .env from PRODUCTION_ENV"
printf '%s\n' "$PRODUCTION_ENV" | python3 deploy/build_env.py --ssh-host "$SSH_HOST" --domain-out "$WORK/domain" --out "$WORK/env"
DOMAIN="$(cat "$WORK/domain")"

# 2 -------------------------------------------------------------------------
step "Prepare the ssh key and the server's host key"
printf '%s\n' "$SSH_PRIVATE_KEY" | tr -d '\r' > "$WORK/key"
chmod 600 "$WORK/key"
if [ -n "${SSH_KNOWN_HOSTS:-}" ]; then
  printf '%s\n' "$SSH_KNOWN_HOSTS" | tr -d '\r' > "$WORK/known_hosts"
  echo "Using the pinned host key from SSH_KNOWN_HOSTS."
else
  echo "WARNING: SSH_KNOWN_HOSTS is not set, so the host key is read now with ssh-keyscan and trusted" \
       "(first use). Pin it with: ssh-keyscan -p $SSH_PORT $SSH_HOST" >&2
  ssh-keyscan -T 15 -p "$SSH_PORT" "$SSH_HOST" > "$WORK/known_hosts" 2>/dev/null
  [ -s "$WORK/known_hosts" ] || { echo "Could not read the host key of $SSH_HOST:$SSH_PORT" >&2; exit 1; }
fi
SSH_OPTS=(-i "$WORK/key" -o BatchMode=yes -o ConnectTimeout=20 -o IdentitiesOnly=yes
          -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$WORK/known_hosts")
TARGET="$SSH_USER@$SSH_HOST"
rsh() { ssh -p "$SSH_PORT" "${SSH_OPTS[@]}" "$TARGET" "$@"; }
rcp() { scp -P "$SSH_PORT" "${SSH_OPTS[@]}" "$@"; }

# 3 -------------------------------------------------------------------------
step "Package the commit"
SHORT="$(git rev-parse --short HEAD)"
LABEL="$(date -u +%Y%m%d-%H%M%S)-$SHORT"
echo "Release label: $LABEL"
# Same file set as deploy.ps1: tracked files, without the .github folder.
git ls-files | grep -v '^\.github/' | tar -czf "$WORK/release.tar.gz" -T -
echo "Archive: $(git ls-files | grep -vc '^\.github/') files, $(du -k "$WORK/release.tar.gz" | cut -f1) KB"

# 4 -------------------------------------------------------------------------
step "Upload to the server"
rsh "mkdir -p $REMOTE_BASE/shared $REMOTE_BASE/incoming"
rcp "$WORK/release.tar.gz" "$TARGET:$REMOTE_BASE/incoming/$LABEL.tar.gz"
rcp "$WORK/env" "$TARGET:$REMOTE_BASE/shared/.env.incoming"
rcp deploy/remote_deploy.sh "$TARGET:$REMOTE_BASE/remote_deploy.sh"

# 5 -------------------------------------------------------------------------
step "Run the deploy on the server"
rsh "sed -i 's/\r\$//' $REMOTE_BASE/remote_deploy.sh && bash $REMOTE_BASE/remote_deploy.sh --release $LABEL --port $APP_PORT"

# 6 -------------------------------------------------------------------------
# The server already passed its own health check and smoke test above. This extra look from the outside can fail
# for reasons that are not the app's fault (Cloudflare may block an unknown client), so it only warns.
if [ -n "$DOMAIN" ]; then
  step "Look at the public site: https://$DOMAIN"
  ok=0
  for i in 1 2 3 4 5 6; do
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 -A 'PrintQ-deploy-check/1.0' "https://$DOMAIN/accounts/login/" || true)"
    echo "attempt $i: HTTP $code"
    if [ "$code" = "200" ]; then ok=1; break; fi
    sleep 10
  done
  if [ "$ok" != "1" ]; then
    echo "::warning::The deploy finished and the server's own checks passed, but https://$DOMAIN did not answer 200 from GitHub (last: HTTP $code). Check it in a browser. A 403 usually means Cloudflare blocked this check."
  fi
fi

echo
echo "Deployed release $LABEL${DOMAIN:+ -> https://$DOMAIN}"
