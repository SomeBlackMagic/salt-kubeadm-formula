#!/usr/bin/env bash
set -euo pipefail

mode="${1:?usage: run.sh <minion|ssh>}"
artifacts=/tmp/kubeadm-acceptance
mkdir -p "${artifacts}"
printf '%s\n' "${mode}" >"${artifacts}/transport"

run_orchestrate() {
  salt-run state.orchestrate \
    orch.kubeadm.bootstrap saltenv=base pillarenv=base "$@"
}

run_target() {
  if [[ "${mode}" == "ssh" ]]; then
    salt-ssh -i master-1 "$@"
  else
    salt master-1 "$@"
  fi
}

test ! -e /etc/kubernetes/admin.conf
test ! -e /etc/kubernetes/manifests/kube-apiserver.yaml

# Dry-run step events use the kubeadm/test/ prefix; no failure event.
timeout 900 salt-run state.event \
  tagmatch='kubeadm/test/bootstrap/*' count=6 \
  >"${artifacts}/test-mode-event.log" 2>&1 &
test_event_pid=$!
sleep 2
run_orchestrate test=True >"${artifacts}/test-mode.log" 2>&1
wait "${test_event_pid}"
grep -q 'InitConfiguration' "${artifacts}/test-mode.log"
grep -q 'controlPlaneEndpoint 127.0.0.2:7443 is reachable' \
  "${artifacts}/test-mode.log"
for step in start node-states preflight init healthy 'done'; do
  grep -q "kubeadm/test/bootstrap/${step}/master-1" \
    "${artifacts}/test-mode-event.log"
done
test ! -e /etc/kubernetes/admin.conf
test ! -e /etc/kubernetes/manifests/kube-apiserver.yaml

if run_target state.apply kubeadm.reset \
  >"${artifacts}/reset-refused.log" 2>&1; then
  echo 'reset without confirmation unexpectedly succeeded' >&2
  exit 1
fi
grep -q 'confirm_reset' "${artifacts}/reset-refused.log"

# Listen for `count` bootstrap events in the background; sets event_pid.
watch_events() {
  local log="$1" tagmatch="$2" count="$3"
  timeout 900 salt-run state.event \
    tagmatch="${tagmatch}" count="${count}" >"${log}" 2>&1 &
  event_pid=$!
  sleep 2
}

# Fail-closed guard: a master that cannot be checked refuses the bootstrap.
make_master_unreachable() {
  if [[ "${mode}" == "ssh" ]]; then
    cp /etc/salt/roster /etc/salt/roster.orig
    printf '  port: 1\n' >>/etc/salt/roster
  else
    systemctl stop salt-minion
  fi
}
restore_master() {
  if [[ "${mode}" == "ssh" ]]; then
    mv /etc/salt/roster.orig /etc/salt/roster
  else
    systemctl start salt-minion
    for _ in $(seq 1 30); do
      salt master-1 test.ping --timeout=5 >/dev/null 2>&1 && return 0
      sleep 2
    done
    echo 'salt-minion did not come back' >&2
    return 1
  fi
}

make_master_unreachable
if run_orchestrate >"${artifacts}/unverified-refused.log" 2>&1; then
  restore_master
  echo 'bootstrap with an unreachable master unexpectedly succeeded' >&2
  exit 1
fi
restore_master
grep -q 'Unable to verify' "${artifacts}/unverified-refused.log"
test ! -e /etc/kubernetes/admin.conf

systemctl stop haproxy
watch_events "${artifacts}/lb-refused-event.log" 'kubeadm/bootstrap/failed/*' 1
if run_orchestrate >"${artifacts}/lb-refused.log" 2>&1; then
  echo 'bootstrap with an unavailable endpoint unexpectedly succeeded' >&2
  exit 1
fi
wait "${event_pid}"
grep -q 'endpoint_precheck' "${artifacts}/lb-refused.log"
grep -q 'kubeadm/bootstrap/failed/master-1' "${artifacts}/lb-refused-event.log"
test ! -e /etc/kubernetes/admin.conf
systemctl start haproxy

# Opt-in `kubeadm init --dry-run` needs kubeadm on the node: apply the node
# states first, then a test=True bootstrap must still create nothing.
run_target state.apply containerd >"${artifacts}/node-states.log" 2>&1
run_target state.apply kubeadm >>"${artifacts}/node-states.log" 2>&1
run_orchestrate test=True \
  pillar='{"kubeadm": {"orchestrate": {"init_dry_run": true}}}' \
  >"${artifacts}/test-mode-dry-run.log" 2>&1
grep -q 'kubeadm init --dry-run passed' "${artifacts}/test-mode-dry-run.log"
test ! -e /etc/kubernetes/admin.conf
test ! -e /etc/kubernetes/manifests/kube-apiserver.yaml
if compgen -G '/etc/kubernetes/tmp/kubeadm-init-dryrun*' >/dev/null; then
  echo 'kubeadm init --dry-run output was left behind' >&2
  exit 1
fi

# start, node-states, preflight, init, healthy, done
watch_events "${artifacts}/event.log" 'kubeadm/bootstrap/*' 6

run_orchestrate >"${artifacts}/bootstrap.log" 2>&1
wait "${event_pid}"
for step in start node-states preflight init healthy 'done'; do
  grep -q "kubeadm/bootstrap/${step}/master-1" "${artifacts}/event.log"
done

if run_orchestrate >"${artifacts}/repeat-refused.log" 2>&1; then
  echo 'repeated bootstrap unexpectedly succeeded' >&2
  exit 1
fi
grep -qi 'cluster exists' "${artifacts}/repeat-refused.log"

# The guard must also see the cluster through the masters when the LB is down.
systemctl stop haproxy
if run_orchestrate >"${artifacts}/repeat-lb-down-refused.log" 2>&1; then
  systemctl start haproxy
  echo 'repeated bootstrap with the LB down unexpectedly succeeded' >&2
  exit 1
fi
systemctl start haproxy
grep -qi 'cluster exists' "${artifacts}/repeat-lb-down-refused.log"
