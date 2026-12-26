#!/usr/bin/env bash
# Phase 3 acceptance scenario, run as root on lb-1 (salt-master) by stand.sh:
#   bootstrap master-1 -> dry run -> induced failure -> join in batches ->
#   idempotent rerun -> label reconciliation.
# Logs go to /tmp/kubeadm-acceptance on lb-1; test/integration/join checks
# them. kubectl/kubeadm live on master-1 and are called through Salt.
set -euo pipefail

mode="${1:?usage: run.sh <minion|ssh>}"
artifacts=/tmp/kubeadm-acceptance
stand=/srv/kitchen-stand
kubectl_cmd='/usr/local/bin/kubectl --kubeconfig /etc/kubernetes/admin.conf'
token_re='[a-z0-9]{6}\.[a-z0-9]{16}'
mkdir -p "${artifacts}"
printf '%s\n' "${mode}" >"${artifacts}/transport"

fail() {
  echo "FAILED: $*" >&2
  exit 1
}

run_orchestrate() {
  local sls="$1"
  shift
  salt-run state.orchestrate "${sls}" saltenv=base pillarenv=base "$@"
}

run_on() {
  local target="$1"
  shift
  if [[ "${mode}" == "ssh" ]]; then
    salt-ssh "${target}" "$@"
  else
    salt "${target}" "$@"
  fi
}

# Runs a shell command on master-1 through Salt: prints its stdout, returns
# its exit status.
on_master() {
  local static=()
  [[ "${mode}" == "minion" ]] && static=(--static)
  run_on master-1 --out=json "${static[@]}" cmd.run_all "$1" \
    | /opt/saltstack/salt/bin/python3 -c '
import json, sys
ret = json.load(sys.stdin)["master-1"]
if isinstance(ret, dict) and "return" in ret and "retcode" not in ret:
    ret = ret["return"]
if not isinstance(ret, dict) or "retcode" not in ret:
    sys.exit("unexpected Salt return: %r" % (ret,))
if ret["stdout"]:
    print(ret["stdout"])
sys.exit(ret["retcode"])'
}

kubectl() { on_master "${kubectl_cmd} $*"; }

# Exit status of `test -e <path>` on a node, through Salt.
exists_on() {
  run_on "$1" --out=txt cmd.retcode "test -e $2" | grep -q ': 0$'
}

# Everything on the event bus until stop_events; sets events_pid.
# Unbuffered: the listener is killed, not left to exit on its own.
watch_events() {
  PYTHONUNBUFFERED=1 salt-run state.event tagmatch="$2" >"$1" 2>&1 &
  events_pid=$!
  sleep 2
}
stop_events() {
  sleep 3
  kill "${events_pid}" 2>/dev/null || true
  wait "${events_pid}" 2>/dev/null || true
}

formula_tokens() {
  on_master '/usr/local/bin/kubeadm token list' 2>/dev/null \
    | grep -c 'orch.kubeadm.join-worker' || true
}

assert_no_token() {
  local log
  for log in "$@"; do
    if grep -Eq "${token_re}" "${log}"; then
      fail "bootstrap token in ${log}"
    fi
  done
}

# --- 1. control plane -----------------------------------------------------------
run_orchestrate orch.kubeadm.bootstrap >"${artifacts}/bootstrap.log" 2>&1 \
  || fail 'orch.kubeadm.bootstrap (see bootstrap.log)'
kubectl get node master-1 >/dev/null \
  || fail 'Node master-1 (nodeRegistration.name) not registered'

# --- 2. dry run: nothing joins, no token is issued ------------------------------
watch_events "${artifacts}/test-mode-event.log" 'kubeadm/test/join-worker/*'
run_orchestrate orch.kubeadm.join-worker test=True \
  >"${artifacts}/test-mode.log" 2>&1 || fail 'dry run (see test-mode.log)'
stop_events
grep -q 'kind: JoinConfiguration' "${artifacts}/test-mode.log" \
  || fail 'dry run does not show the JoinConfiguration'
for worker in worker-1 worker-2; do
  ! exists_on "${worker}" /etc/kubernetes/kubelet.conf \
    || fail "dry run joined ${worker}"
done
[[ "$(formula_tokens)" == 0 ]] || fail 'dry run issued a bootstrap token'
assert_no_token "${artifacts}/test-mode.log"

# --- 3. induced failure: worker-2 fails preflight (port 10250 taken) ------------
# Batch 1 = worker-2 fails and is reset; batch 2 = worker-1 never starts.
run_on worker-2 cmd.run \
  "systemd-run --quiet --unit kitchen-port-blocker /opt/saltstack/salt/bin/python3 ${stand}/scripts/port-blocker.py" \
  >/dev/null
watch_events "${artifacts}/failure-event.log" 'kubeadm/join-worker/*'
if run_orchestrate orch.kubeadm.join-worker \
  pillar='{"kubeadm": {"orchestrate": {"join_worker": {"targets": ["worker-2", "worker-1"], "batch_size": 1}}}}' \
  >"${artifacts}/failure.log" 2>&1; then
  fail 'join with a blocked kubelet port unexpectedly succeeded'
fi
stop_events
run_on worker-2 cmd.run 'systemctl stop kitchen-port-blocker' >/dev/null
grep -q 'Port-10250' "${artifacts}/failure.log" \
  || fail 'failure.log does not show the preflight error'
grep -q 'Reset: worker-2' "${artifacts}/failure.log" \
  || fail 'failed worker-2 was not cleaned up'
! exists_on worker-2 /etc/kubernetes || fail 'worker-2 was not reset'
! exists_on worker-1 /usr/local/bin/kubeadm \
  || fail 'batch 2 (worker-1) started after batch 1 failed'
if kubectl get node worker-2 >/dev/null 2>&1; then
  fail 'failed worker-2 left a Node behind'
fi
[[ "$(formula_tokens)" == 0 ]] || fail 'token not deleted after a failed batch'
assert_no_token "${artifacts}/failure.log"

# --- 4. join both workers in batches of one -------------------------------------
watch_events "${artifacts}/join-event.log" 'kubeadm/join-worker/*'
run_orchestrate orch.kubeadm.join-worker \
  pillar='{"kubeadm": {"orchestrate": {"join_worker": {"batch_size": 1}}}}' \
  >"${artifacts}/join.log" 2>&1 || fail 'worker join (see join.log)'
stop_events
for worker in worker-1 worker-2; do
  kubectl get node "${worker}" >/dev/null \
    || fail "Node ${worker} not registered"
  ! exists_on "${worker}" /etc/kubernetes/kubeadm/join.yaml \
    || fail "join.yaml left on ${worker}"
done
[[ "$(formula_tokens)" == 0 ]] || fail 'token not deleted after the join'
assert_no_token "${artifacts}/join.log"

# --- 5. rerun is a no-op; a registered target is refused ------------------------
run_orchestrate orch.kubeadm.join-worker >"${artifacts}/rerun.log" 2>&1 \
  || fail 'rerun (see rerun.log)'
grep -q 'No worker nodes to join' "${artifacts}/rerun.log" \
  || fail 'rerun was not a no-op'
if run_orchestrate orch.kubeadm.join-worker \
  pillar='{"kubeadm": {"orchestrate": {"join_worker": {"targets": ["worker-1"]}}}}' \
  >"${artifacts}/registered-refused.log" 2>&1; then
  fail 'join of a registered node unexpectedly succeeded'
fi
grep -q 'Node already registered: worker-1' \
  "${artifacts}/registered-refused.log" || fail 'registered node not refused'

# --- 6. labels: drop one from the pillar, keep foreign ones ---------------------
kubectl label node worker-1 --overwrite kitchen.test/foreign=keep \
  >/dev/null
sed -i '/kitchen.test\/removable/d' "${stand}/pillar/worker_1.sls"
if [[ "${mode}" == "minion" ]]; then
  salt worker-1 saltutil.refresh_pillar >/dev/null
fi
salt-run kubeadm.node_meta source=master-1 node=worker-1 \
  transport="${mode}" test=True >"${artifacts}/meta-test-mode.log" 2>&1
kubectl get node worker-1 -o json \
  | grep -q 'kitchen.test/removable' || fail 'node_meta test=True changed labels'
salt-run kubeadm.node_meta source=master-1 node=worker-1 \
  transport="${mode}" >"${artifacts}/meta.log" 2>&1 || fail 'node_meta'
kubectl get nodes -o json >"${artifacts}/nodes.json"
