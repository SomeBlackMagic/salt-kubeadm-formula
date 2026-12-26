#!/usr/bin/env bash
# Build the Debian 13 VM image (qcow2) for the Proxmox VM templates in Docker;
# the qcow2 lands next to this script (test/proxmox/qcow/<NAME>.qcow2).
#
#   SALT_VERSION=3008.5  test/proxmox/qcow/run.sh  # -> debian-13-salt-3008-5.qcow2
#   SALT_VERSION=3006.30 test/proxmox/qcow/run.sh  # -> debian-13-salt-3006-30.qcow2
#
# Environment: SALT_VERSION, NAME, DISK_SIZE [20G], CONSOLE_JOURNAL [1]
# (see Dockerfile). /dev/kvm is passed through when available, otherwise
# libguestfs falls back to TCG (much slower).
set -euo pipefail

cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

BUILDER_IMAGE="${BUILDER_IMAGE:-salt-kubeadm-formula/qcow-builder:trixie}"

docker build -t "${BUILDER_IMAGE}" .

# Test SSH key: authorized for the `kitchen` user baked into the image.
key="$(../../ssh/ensure-key.sh)"

args=(
  --rm
  -v "${PWD}:/out"
  -v "${key}.pub:/build/authorized_keys:ro"
  -e OUT_UID="$(id -u)" -e OUT_GID="$(id -g)"
)
for var in SALT_VERSION NAME DISK_SIZE CONSOLE_JOURNAL IMAGE_BASE IMAGE_FILE; do
  [[ -n "${!var:-}" ]] && args+=(-e "${var}=${!var}")
done
if [[ -r /dev/kvm && -w /dev/kvm ]]; then
  args+=(--device /dev/kvm)
else
  echo "/dev/kvm not available: using TCG (slow)" >&2
  args+=(-e LIBGUESTFS_BACKEND_SETTINGS=force_tcg)
fi
[[ -t 1 ]] && args+=(-t)

exec docker run "${args[@]}" "${BUILDER_IMAGE}"