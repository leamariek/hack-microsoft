#!/usr/bin/env bash
# Create the Star Fleet VM in Azure. Run AFTER `az login` works. Safe to re-run (reuses the group and the VM).
# usage: deploy/azure/deploy_vm.sh [resource-group=hack-rg] [location=westus3] [vm=starfleet-ground]
set -euo pipefail
RG="${1:-hack-rg}"; LOC="${2:-westus3}"; VM="${3:-starfleet-ground}"
az account show >/dev/null 2>&1 || { echo "STOP: not signed in. Run: az login --tenant <tenant-id> --use-device-code"; exit 1; }
echo "Subscription: $(az account show --query name -o tsv)"
az group show -n "$RG" >/dev/null 2>&1 && echo "Using existing group $RG" || az group create -n "$RG" -l "$LOC" -o none
if az vm show -g "$RG" -n "$VM" >/dev/null 2>&1; then echo "VM $VM exists"; else
  az vm create -g "$RG" -n "$VM" --image Canonical:ubuntu-24_04-lts:server:latest --size Standard_B2s \
    --admin-username azureuser --generate-ssh-keys --public-ip-sku Standard \
    --custom-data "$(dirname "$0")/cloud-init.yaml" -o none
fi
IP="$(az vm show -d -g "$RG" -n "$VM" --query publicIps -o tsv)"
echo "VM ready at $IP. cloud-init needs about 3 minutes to finish installing."
echo "$IP" > "$(dirname "$0")/.vm_ip"
echo "Next: deploy/azure/finish_on_vm.sh   (copies the token and database, starts the services)"
