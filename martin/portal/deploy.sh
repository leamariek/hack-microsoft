#!/usr/bin/env bash
# Deploy the Star Fleet ops portal to Vercel (project "spacerace-ops").
#
# What it does, in order:
#   1. stops unless the Vercel CLI is logged in (npx vercel whoami). It never logs in for you.
#   2. links or creates the project spacerace-ops (run from portal/).
#   3. SITE_PASSWORD: generates a random 20-character password, stores it ONLY in Vercel env
#      (production), and prints it ONCE to this terminal. It is not written to any file or log.
#   4. PUBLISH_SECRET: random 48 hex chars, stored in portal/.publish_secret (gitignored, chmod 600)
#      and in Vercel env. Reused if the file already exists.
#   5. creates a Vercel Blob store and connects it (BLOB_READ_WRITE_TOKEN is added by Vercel).
#   6. vercel deploy --prod, then prints the command to start the publisher in Vercel mode.
#
# Usage:  cd portal && ./deploy.sh            (first time: run `npx vercel login` yourself first)
set -euo pipefail
cd "$(dirname "$0")"
VC="npx --yes vercel@latest --scope cavalapps-gmailcoms-projects"

if ! $VC whoami >/dev/null 2>&1; then
  echo "STOP: the Vercel CLI is not logged in on this Mac."
  echo "Martin: run 'npx vercel login' yourself, then run portal/deploy.sh again. Nothing was changed."
  exit 1
fi
echo "Vercel user: $($VC whoami 2>/dev/null | tail -1)"

# 2. link / create
$VC link --yes --project spacerace-ops >/dev/null

# 3. site password: generated in memory, sent to Vercel on stdin, printed once
SITE_PASSWORD="$(python3 -c 'import secrets,string;print("".join(secrets.choice(string.ascii_letters+string.digits) for _ in range(20)),end="")')"
$VC env rm SITE_PASSWORD production --yes >/dev/null 2>&1 || true
printf '%s' "$SITE_PASSWORD" | $VC env add SITE_PASSWORD production >/dev/null

# 4. publish secret
umask 077
if [ ! -s .publish_secret ]; then
  python3 -c 'import secrets;print(secrets.token_hex(24),end="")' > .publish_secret
fi
chmod 600 .publish_secret
$VC env rm PUBLISH_SECRET production --yes >/dev/null 2>&1 || true
$VC env add PUBLISH_SECRET production < .publish_secret >/dev/null

# 5. blob store (safe to re-run; an existing store with this name just errors and we carry on)
$VC blob store add spacerace-ops-state >/dev/null 2>&1 || echo "(blob store exists or needs connecting in the dashboard: Storage > Blob > connect to spacerace-ops)"

# 6. deploy
npm install --silent --no-audit --no-fund
URL="$($VC deploy --prod --yes | tail -1)"
echo
echo "Deployed: $URL"
echo "SITE PASSWORD (shown once, give it to Lea, not saved anywhere): $SITE_PASSWORD"
unset SITE_PASSWORD
echo
echo "Start publishing to Vercel (from the repo root):"
echo "  tmux new-session -d -s sr-portal-vercel 'PYTHONPATH=. .venv/bin/python -m portal.publish --vercel $URL'"
