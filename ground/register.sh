#!/usr/bin/env bash
# Register the team on the match server. Run once, by one teammate.
# Usage: SPACERACE_API_URL=https://... PASSCODE=... TEAM_EMAIL=... ./ground/register.sh
set -euo pipefail
: "${SPACERACE_API_URL:?set the match server URL from Discord}"
: "${PASSCODE:?set the enrollment passcode from Discord}"
: "${TEAM_EMAIL:?set a contact email for the team}"

curl -fsSL -X POST -H "Content-Type: application/json" \
  -d "$(jq -n --arg e "$TEAM_EMAIL" --arg p "$PASSCODE" \
    '{name:"Star Fleet", email:$e, members:["Lea","Martin"], passcode:$p}')" \
  "$SPACERACE_API_URL/v1/register" | tee /dev/stderr | jq -r .token
# Save the sr-... token into .env as SPACERACE_API_TOKEN (never commit it).
