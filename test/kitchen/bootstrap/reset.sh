#!/usr/bin/env bash
set -euo pipefail

mode="${1:?usage: reset.sh <minion|ssh>}"
artifacts=/tmp/kubeadm-acceptance

# A leftover IPVS virtual service that kubeadm.reset must clear.
ipvsadm -A -t 10.255.255.1:80 -s rr
ipvsadm -Ln >"${artifacts}/ipvs-before-reset.log"
grep -q '10.255.255.1:80' "${artifacts}/ipvs-before-reset.log"

if [[ "${mode}" == "ssh" ]]; then
  salt-ssh -i master-1 state.apply kubeadm.reset \
    pillar='{"kubeadm":{"confirm_reset":true}}' \
    >"${artifacts}/reset-confirmed.log" 2>&1
else
  salt master-1 state.apply kubeadm.reset \
    pillar='{"kubeadm":{"confirm_reset":true}}' \
    >"${artifacts}/reset-confirmed.log" 2>&1
fi

test ! -e /etc/kubernetes
test ! -e /var/lib/etcd
test ! -e /etc/cni/net.d
ipvsadm -Ln >"${artifacts}/ipvs-after-reset.log"
if grep -q '10.255.255.1:80' "${artifacts}/ipvs-after-reset.log"; then
  echo 'kubeadm.reset left IPVS rules behind' >&2
  exit 1
fi
