#!/usr/bin/env bash
# Test-only SSH key pair of the kitchen stands: baked into the Proxmox images
# (test/proxmox/{qcow,lxc}) and used by kitchen / the stand scripts.
# Generates test/ssh/kitchen_ed25519{,.pub} when missing (both git-ignored:
# the key opens root on every test VM) and prints the private key path.
#
#   key="$(test/ssh/ensure-key.sh)"
set -euo pipefail

key="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/kitchen_ed25519"

if [[ ! -f "${key}" ]]; then
  ssh-keygen -q -t ed25519 -N '' -C 'salt-kubeadm-formula-kitchen (test only)' -f "${key}" >&2
  echo "generated test SSH key ${key}" >&2
elif [[ ! -f "${key}.pub" ]]; then
  ssh-keygen -y -f "${key}" >"${key}.pub"
fi
chmod 0600 "${key}"

printf '%s\n' "${key}"