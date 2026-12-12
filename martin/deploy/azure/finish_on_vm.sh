#!/usr/bin/env bash
# Copy the secrets and the database to the VM and start the services. Secrets travel over ssh only, never through git or cloud-init.
set -euo pipefail
cd "$(dirname "$0")/../.."
IP="$(cat deploy/azure/.vm_ip)"; S="ssh -o StrictHostKeyChecking=accept-new azureuser@$IP"
$S 'cloud-init status --wait >/dev/null 2>&1; test -d ~/spacerace/.venv && echo "install ok"'
scp -q .env azureuser@$IP:spacerace/.env
[ -f portal/.publish_secret ] && scp -q portal/.publish_secret azureuser@$IP:spacerace/portal/.publish_secret || true
[ -f data/stream.db ] && scp -q data/stream.db azureuser@$IP:spacerace/data/stream.db || true
$S 'chmod 600 ~/spacerace/.env; sudo systemctl enable --now sr-ingest sr-portal; sleep 5; systemctl is-active sr-ingest sr-portal'
echo "Ingestor and portal publisher running on $IP. The swarm unit is installed but NOT started (dry-run only; start with: ssh azureuser@$IP sudo systemctl start sr-swarm)."
echo "Stop the Mac copies afterwards so two ingestors do not compete: tmux kill-session -t =sr-ingest ; tmux kill-session -t =sr-portal-vercel"
