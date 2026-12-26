#!/usr/bin/env bash
# Build the Debian 13 LXC template of the stand's lb-1 container (salt-master
# + haproxy) in Docker; the template lands next to this script
# (test/proxmox/lxc/<NAME>.tar.zst). Upload it to a Proxmox storage with the
# `vztmpl` content type.
#
#   SALT_VERSION=3008.5  test/proxmox/lxc/run.sh  # -> debian-13-salt-lb-3008-5.tar.zst
#   SALT_VERSION=3006.30 test/proxmox/lxc/run.sh  # -> debian-13-salt-lb-3006-30.tar.zst
#
# Environment: SALT_VERSION (required), NAME, BASE_FILE [latest amd64
# debian-13-standard in the catalog, e.g. debian-13-standard_13.6-1_amd64.tar.zst],
# APLINFO_URL, IMAGES_URL (see Dockerfile).
set -euo pipefail

cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"

BUILDER_IMAGE="${BUILDER_IMAGE:-salt-kubeadm-formula/lxc-builder:trixie}"

docker build -t "${BUILDER_IMAGE}" .

# Test SSH key: authorized for root in the template.
key="$(../../ssh/ensure-key.sh)"

args=(
  --rm
  -v "${PWD}:/out"
  -v "${key}.pub:/build/authorized_keys:ro"
  # mount /proc in the build chroot (Salt onedir needs it to find its libs)
  --cap-add SYS_ADMIN --security-opt apparmor=unconfined
  -e OUT_UID="$(id -u)" -e OUT_GID="$(id -g)"
)
for var in SALT_VERSION NAME BASE_FILE APLINFO_URL IMAGES_URL; do
  [[ -n "${!var:-}" ]] && args+=(-e "${var}=${!var}")
done
[[ -t 1 ]] && args+=(-t)

exec docker run "${args[@]}" "${BUILDER_IMAGE}"
