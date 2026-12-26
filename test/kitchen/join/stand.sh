#!/usr/bin/env bash
# Multi-node join acceptance: kitchen `post_converge` hook, runs on the
# workstation (kitchen.terraform.yml). Reads the addresses from the
# kitchen-terraform workspace, ships the formula to every machine, wires Salt
# (lb-1 = salt-master + haproxy in front of the apiserver) and runs run.sh on
# lb-1.
#
#   stand.sh <minion|ssh>
#
# Environment: KITCHEN_INSTANCE_NAME (set by kitchen), STAND_WORKSPACE
# [kitchen-terraform-<instance>; set it to run on a hand-made stand],
# KITCHEN_SSH_USER [kitchen], KITCHEN_SSH_KEY [test/ssh/kitchen_ed25519],
# CONTAINERD_FORMULA_PATH [../salt-containerd-formula].
#
# Logins: the VMs as KITCHEN_SSH_USER with sudo, lb-1 (LXC, no cloud-init,
# no sudo) as root; the test key is baked into both images.
set -euo pipefail

mode="${1:?usage: stand.sh <minion|ssh>}"
if [[ -n "${STAND_WORKSPACE:-}" ]]; then
  workspace="${STAND_WORKSPACE}"
else
  workspace="kitchen-terraform-${KITCHEN_INSTANCE_NAME:?run as a kitchen hook or set KITCHEN_INSTANCE_NAME / STAND_WORKSPACE}"
fi

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
module="${root}/test/terraform/join"
client="${root}/test/terraform/bin/terraform"
containerd="${CONTAINERD_FORMULA_PATH:-${root}/../salt-containerd-formula}"
ssh_user="${KITCHEN_SSH_USER:-kitchen}"
ssh_key="${KITCHEN_SSH_KEY:-${root}/test/ssh/kitchen_ed25519}"
stand=/srv/kitchen-stand
artifacts=/tmp/kubeadm-acceptance

ssh_opts=(
  -i "${ssh_key}"
  -o BatchMode=yes
  -o StrictHostKeyChecking=no
  -o UserKnownHostsFile=/dev/null
  -o LogLevel=ERROR
  -o ConnectTimeout=10
)

log() { printf '[stand] %s\n' "$*" >&2; }

# The remote commands are built here on purpose (fixed paths, IPs, IDs).
# shellcheck disable=SC2029
on() {
  local ip="$1"
  shift
  ssh "${ssh_opts[@]}" "${ssh_user}@${ip}" "$@"
}
# shellcheck disable=SC2029
on_lb() { ssh "${ssh_opts[@]}" "root@${lb_ip}" "$@"; }

wait_ssh() {
  local _attempt
  for _attempt in $(seq 1 60); do
    "$@" true 2>/dev/null && return 0
    sleep 10
  done
  "$@" true
}

[[ -d "${containerd}/containerd" ]] || {
  echo "containerd formula not found at ${containerd} (CONTAINERD_FORMULA_PATH)" >&2
  exit 1
}

# --- addresses ----------------------------------------------------------------
tf_output() { TF_WORKSPACE="${workspace}" "${client}" -chdir="${module}" output "$@"; }
hosts_json="$(tf_output -json hosts)"
lb_ip="$(tf_output -raw lb_host)"
declare -A ip_of=()
ids=()
while read -r id ip; do
  ip_of["${id}"]="${ip}"
  ids+=("${id}")
done < <(
  python3 -c 'import json, sys
for name, ip in sorted(json.load(sys.stdin).items()):
    print(name, ip)' <<<"${hosts_json}"
)
[[ -n "${ip_of[master-1]:-}" ]] || { echo "no master-1 in the tofu outputs" >&2; exit 1; }
log "lb-1=${lb_ip} nodes: $(for id in "${ids[@]}"; do printf '%s=%s ' "${id}" "${ip_of[${id}]}"; done)"

wait_ssh on_lb
if on_lb test -e "${artifacts}/joined"; then
  log 'join scenario already done, skipping (destroy to rerun)'
  exit 0
fi

# --- wait for cloud-init on the VMs ---------------------------------------------
for id in "${ids[@]}"; do
  wait_ssh on "${ip_of[${id}]}"
  on "${ip_of[${id}]}" 'cloud-init status --wait >/dev/null || true'
done

# --- payload --------------------------------------------------------------------
work="$(mktemp -d)"
trap 'rm -rf "${work}"' EXIT
mkdir -p "${work}/salt" "${work}/pillar" "${work}/scripts"
cp -a "${root}/kubeadm" "${root}/orch" "${work}/salt/"
for dir in "${root}"/_*/ "${containerd}"/_*/; do
  name="$(basename "${dir}")"
  mkdir -p "${work}/salt/${name}"
  cp -a "${dir}." "${work}/salt/${name}/"
done
cp -a "${containerd}/containerd" "${work}/salt/"
cp -a "${root}/test/salt/pillar/join_acceptance/." "${work}/pillar/"
cp -a "${root}/test/kitchen/join/." "${work}/scripts/"
find "${work}" -name '__pycache__' -prune -exec rm -rf {} +
tar -C "${work}" -czf "${work}.tgz" salt pillar scripts
trap 'rm -rf "${work}" "${work}.tgz"' EXIT

log 'shipping the payload to lb-1'
on_lb "rm -rf ${stand} && mkdir -p ${stand} && tar -C ${stand} -xzf -" <"${work}.tgz"
for id in "${ids[@]}"; do
  log "shipping the payload to ${id}"
  on "${ip_of[${id}]}" "sudo rm -rf ${stand} && sudo mkdir -p ${stand} \
    && sudo tar -C ${stand} -xzf -" <"${work}.tgz"
done

# --- Salt wiring ----------------------------------------------------------------
entries=()
for id in "${ids[@]}"; do
  entries+=("${id}=${ip_of[${id}]}")
done
log 'configuring salt-master and haproxy on lb-1'
on_lb bash "${stand}/scripts/setup.sh" master "${mode}" "${lb_ip}" "${entries[@]}"

pubkey=''
if [[ "${mode}" == "ssh" ]]; then
  pubkey="$(on_lb cat /root/.ssh/kitchen.pub)"
fi
for id in "${ids[@]}"; do
  log "configuring ${id}"
  on "${ip_of[${id}]}" sudo bash "${stand}/scripts/setup.sh" node "${mode}" \
    "${id}" "${lb_ip}" "'${pubkey}'"
done

on_lb bash "${stand}/scripts/setup.sh" connect "${mode}" "${ids[@]}"

# --- scenario -------------------------------------------------------------------
log "running the join scenario (${mode}) on lb-1"
status=0
on_lb bash "${stand}/scripts/run.sh" "${mode}" || status=$?

for id in "${ids[@]}"; do
  on "${ip_of[${id}]}" 'sudo systemctl stop kitchen-ps-sampler 2>/dev/null || true'
done

if [[ "${status}" -ne 0 ]]; then
  log "run.sh failed (${status}); logs: ${artifacts} on lb-1 (${lb_ip})"
  exit "${status}"
fi
on_lb touch "${artifacts}/joined"