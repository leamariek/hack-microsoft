#!/usr/bin/env bash
# Star Fleet on Azure Container Apps: one app, one replica, SQLite snapshots on an Azure Files share.
# Usage: deploy/deploy.sh build|infra|image|seed|app|check|logs|cutover   (see deploy/README.md)
# Secrets are read from the repo .env and sent only as Container App secrets. Nothing is printed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCATION="${LOCATION:-westus2}"
RG="${RG:-starfleet-rg}"
ENV_NAME="${ENV_NAME:-starfleet-env}"
APP="${APP:-starfleet}"
SHARE="${SHARE:-fleet-data}"
STORAGE_NAME="fleetdata"
TAG="${TAG:-$(date +%Y%m%d%H%M%S)}"
CODE_DIRS=(ground agents flight astro payload)
SECRET_KEYS=(SPACERACE_API_URL SPACERACE_API_TOKEN ANTHROPIC_API_KEY ANTHROPIC_MODEL SWARM_EFFORT SWARM_STEWARDS
             SWARM_STEWARD_EFFORT DURABLE_API_URL DURABLE_API_KEY DURABLE_API_TOKEN DURABLE_EVENTS_PATH DURABLE_AUTH_HEADER)

die() { echo "deploy: $*" >&2; exit 1; }
CLEAN=()
trap 'rm -rf "${CLEAN[@]}"' EXIT

names() {  # globally unique names derived from the subscription id
  local sub; sub="$(az account show --query id -o tsv)" || die "run az login first"
  SUFFIX="${SUFFIX:-$(printf '%s' "$sub" | sha1sum | cut -c1-6)}"
  ACR="${ACR:-starfleet${SUFFIX}}"
  SA="${SA:-starfleet${SUFFIX}}"
  IMAGE="${ACR}.azurecr.io/starfleet:${TAG}"
}

stage() {  # clean build context: code only
  STAGE="$(mktemp -d)"; CLEAN+=("$STAGE")
  tar -C "$ROOT" --exclude='__pycache__' --exclude='*.db' --exclude='*.db-wal' --exclude='*.db-shm' \
      --exclude='.env*' --exclude='*.token' --exclude='*.pkl' --exclude='logs' --exclude='STOP' \
      -cf - "${CODE_DIRS[@]}" | tar -C "$STAGE" -xf -
  mkdir -p "$STAGE/deploy" && cp "$ROOT/deploy/supervisor.py" "$STAGE/deploy/"
  rm -rf "$STAGE/agents/swarm/runs" "$STAGE/ground/state"  # live state comes from the share
}

sa_key() { az storage account keys list -g "$RG" -n "$SA" --query '[0].value' -o tsv; }

cmd_build() {  # local docker build, no cloud
  stage
  docker build -f "$ROOT/deploy/Dockerfile" -t "starfleet:local" "$STAGE"
}

cmd_infra() {
  names
  az extension add --name containerapp --upgrade --only-show-errors
  for p in Microsoft.App Microsoft.OperationalInsights Microsoft.ContainerRegistry Microsoft.Storage; do
    az provider register -n "$p" --wait
  done
  az group create -n "$RG" -l "$LOCATION" -o none
  az acr create -g "$RG" -n "$ACR" --sku Basic --admin-enabled true -o none
  az storage account create -g "$RG" -n "$SA" -l "$LOCATION" --sku Standard_LRS --kind StorageV2 -o none
  az storage share-rm create -g "$RG" --storage-account "$SA" -n "$SHARE" --quota 10 -o none
  az containerapp env show -g "$RG" -n "$ENV_NAME" -o none 2>/dev/null \
    || az containerapp env create -g "$RG" -n "$ENV_NAME" -l "$LOCATION" -o none
  az containerapp env storage set -g "$RG" -n "$ENV_NAME" --storage-name "$STORAGE_NAME" \
    --azure-file-account-name "$SA" --azure-file-account-key "$(sa_key)" \
    --azure-file-share-name "$SHARE" --access-mode ReadWrite -o none
  echo "infra ready: rg=$RG acr=$ACR storage=$SA env=$ENV_NAME"
}

cmd_image() {
  names; stage
  az acr build -r "$ACR" -t "starfleet:${TAG}" -f "$ROOT/deploy/Dockerfile" "$STAGE"
  echo "$TAG" > "$ROOT/deploy/.last_tag"
}

cmd_seed() {  # cutover step: the laptop's ingestor and swarm must be stopped
  names
  if pgrep -f 'ground/ingestor.py' >/dev/null || pgrep -f 'swarm.py run' >/dev/null; then
    die "stop the local ingestor and swarm first (tmux fleet: Ctrl-C in windows ingestor and swarm)"
  fi
  local key; key="$(sa_key)"
  if [[ "${FORCE:-0}" != 1 ]] && az storage file exists --account-name "$SA" --account-key "$key" \
       --share-name "$SHARE" --path SEEDED --query exists -o tsv | grep -qi true; then
    die "share already seeded (the cloud owns the data now). FORCE=1 overwrites it with the laptop copy"
  fi
  local tmp; tmp="$(mktemp -d)"; CLEAN+=("$tmp")
  (cd "$ROOT" && python3 -c "import sys; sys.path.insert(0, 'deploy'); import supervisor as s; from pathlib import Path; \
print('snapshot:', s.snapshot(Path('.').resolve(), Path(sys.argv[1])))" "$tmp")
  date -u +%FT%TZ > "$tmp/SEEDED"
  az storage file delete --account-name "$SA" --account-key "$key" --share-name "$SHARE" --path lease.json -o none 2>/dev/null || true
  az storage file upload-batch --account-name "$SA" --account-key "$key" --destination "$SHARE" --source "$tmp" -o none
  echo "seeded share $SHARE"
}

cmd_app() {
  names
  TAG="${IMAGE_TAG:-$(cat "$ROOT/deploy/.last_tag" 2>/dev/null || true)}"
  [[ -n "$TAG" ]] || die "no image yet: run deploy/deploy.sh image"
  IMAGE="${ACR}.azurecr.io/starfleet:${TAG}"
  if az containerapp show -g "$RG" -n "$APP" -o none 2>/dev/null; then
    az containerapp update -g "$RG" -n "$APP" --image "$IMAGE" -o none
    echo "updated $APP to $IMAGE (new revision waits for the old one's lease)"
    return
  fi
  [[ -f "$ROOT/.env" ]] || die "$ROOT/.env missing"
  local yaml; yaml="$(umask 077; mktemp --suffix=.yaml)"; CLEAN+=("$yaml")
  ENV_ID="$(az containerapp env show -g "$RG" -n "$ENV_NAME" --query id -o tsv)" \
  ACR_PASSWORD="$(az acr credential show -n "$ACR" --query 'passwords[0].value' -o tsv)" \
  ACR="$ACR" IMAGE="$IMAGE" LOCATION="$LOCATION" STORAGE_NAME="$STORAGE_NAME" KEYS="${SECRET_KEYS[*]}" \
  python3 - "$ROOT/.env" > "$yaml" <<'PY'
import json, os, sys
vals = {}
for line in open(sys.argv[1]).read().splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        k = k.strip().removeprefix("export ").strip()
        vals[k] = v.strip().strip('"').strip("'")
keys = [k for k in os.environ["KEYS"].split() if vals.get(k)]
for need in ("SPACERACE_API_URL", "SPACERACE_API_TOKEN"):
    if need not in keys:
        sys.exit(f"deploy: {need} missing in .env")
sname = lambda k: k.lower().replace("_", "-")
acr = os.environ["ACR"] + ".azurecr.io"
spec = {
  "location": os.environ["LOCATION"],
  "properties": {
    "managedEnvironmentId": os.environ["ENV_ID"],
    "configuration": {
      "activeRevisionsMode": "Single",
      "ingress": {"external": True, "targetPort": 8080, "transport": "auto"},
      "registries": [{"server": acr, "username": os.environ["ACR"], "passwordSecretRef": "acr-password"}],
      "secrets": [{"name": "acr-password", "value": os.environ["ACR_PASSWORD"]}]
                 + [{"name": sname(k), "value": vals[k]} for k in keys],
    },
    "template": {
      "terminationGracePeriodSeconds": 60,
      "containers": [{
        "name": "fleet", "image": os.environ["IMAGE"],
        "resources": {"cpu": 1.0, "memory": "2Gi"},
        "env": [{"name": "DATA_DIR", "value": "/data"}] + [{"name": k, "secretRef": sname(k)} for k in keys],
        "volumeMounts": [{"volumeName": "data", "mountPath": "/data"}],
      }],
      "scale": {"minReplicas": 1, "maxReplicas": 1},
      "volumes": [{"name": "data", "storageType": "AzureFile", "storageName": os.environ["STORAGE_NAME"],
                   "mountOptions": "uid=1000,gid=1000,dir_mode=0750,file_mode=0640,mfsymlinks"}],
    },
  },
}
print(json.dumps(spec, indent=1))
PY
  az containerapp create -g "$RG" -n "$APP" --yaml "$yaml" -o none
  echo "created $APP with $IMAGE"
}

cmd_check() {
  local fqdn; fqdn="$(az containerapp show -g "$RG" -n "$APP" --query properties.configuration.ingress.fqdn -o tsv)"
  echo "status: https://$fqdn/status"
  curl -fsS "https://$fqdn/status" | python3 -c "import json,sys; d=json.load(sys.stdin); \
print({k: d.get(k) for k in ('ok','latest_tick','db_head','stream_gaps')}); print('swarm:', bool(d.get('swarm')))"
}

cmd_logs() { az containerapp logs show -g "$RG" -n "$APP" --tail 100 --follow; }

cmd_cutover() { cmd_seed; cmd_app; echo "wait 1 to 2 min, then: deploy/deploy.sh check"; }

case "${1:-}" in
  build|infra|image|seed|app|check|logs|cutover) "cmd_$1" ;;
  *) die "usage: $0 build|infra|image|seed|app|check|logs|cutover" ;;
esac
