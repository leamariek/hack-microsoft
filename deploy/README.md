# Star Fleet on Azure Container Apps

One Container App `starfleet`, exactly one replica, runs `deploy/supervisor.py`: the cockpit on port 8080 (public HTTPS: console at `/`, `/status` and `/health` passed through), status on 1212 inside the container, ingestor, swarm.

- Data: live SQLite stays on container disk. Every 30 s and on shutdown the supervisor snapshots `match.db`, `swarm.db`, `journal.db` and the swarm's state files (`orders/`, `runs/`, `evidence/`, `qualified.json`, `status.json`, `ground/state/`) to the Azure Files share `fleet-data`, and restores them on start. A restart loses at most 30 s of rows; the ingestor refills them from its cursor.
- One reader: a lease on the share. A new revision serves `/status` at once but starts ingestor and swarm only after the old one wrote its final snapshot and released the lease (or 90 s after a crash). Without `SEEDED` on the share it never starts the ingestor.
- Keys: `deploy.sh app` reads `.env` and stores every key as a Container App secret. The image holds code only.

## Commands (after `az login`)

```bash
cd /home/lea/hack_microsoft
az account set --subscription "<subscription>"
deploy/deploy.sh infra     # resource group, registry, storage share, Container Apps environment (westus2)
deploy/deploy.sh image     # builds the image in the registry from a clean code-only stage
# Cutover: stop the laptop reader first, in tmux session fleet: Ctrl-C in windows ingestor and swarm
deploy/deploy.sh cutover   # seeds the share from the laptop databases, then creates the app
deploy/deploy.sh check     # about 2 min later: prints the public /status URL, tick, swarm present
deploy/deploy.sh logs      # follow the container log
```

Keep the laptop `status` window if you like (read-only). Never restart the laptop ingestor once the cloud runs.

## Later

- New code: `deploy/deploy.sh image && deploy/deploy.sh app` (new revision, lease handover, no double reader).
- Changed key in `.env`: `az containerapp secret set -g starfleet-rg -n starfleet --secrets spacerace-api-token=<value>`, then `deploy/deploy.sh image && deploy/deploy.sh app`.
- Stop the swarm in the cloud: `az containerapp exec -g starfleet-rg -n starfleet --command "touch agents/swarm/STOP"`.
- Back to the laptop: `az containerapp delete -g starfleet-rg -n starfleet`, download `snap/` from the share, start tmux.
- Overrides: `LOCATION`, `RG`, `APP` environment variables. Local test build: `deploy/deploy.sh build`.
- Test: `python3 -m unittest deploy/test_supervisor.py`.
