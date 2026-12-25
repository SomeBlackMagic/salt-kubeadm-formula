#!/usr/bin/env bash
set -euo pipefail

mode="${1:?usage: setup.sh <minion|ssh>}"
salt_root=/opt/saltstack/salt
master_config=/etc/salt/master.d/kitchen.conf
pillar_file=/tmp/kitchen/srv/pillar/default.sls

if [[ "${mode}" != "minion" && "${mode}" != "ssh" ]]; then
  echo "unsupported transport: ${mode}" >&2
  exit 2
fi

for command in salt salt-master salt-run salt-ssh; do
  ln -sfn "${salt_root}/${command}" "/usr/local/bin/${command}"
done

mkdir -p /etc/salt/master.d /etc/salt/minion.d /var/run/salt/master
cat >"${master_config}" <<'EOF'
interface: 127.0.0.1
auto_accept: true
file_roots:
  base:
    - /tmp/kitchen/srv/salt
pillar_roots:
  base:
    - /tmp/kitchen/srv/pillar
nodegroups:
  k8s-masters: 'L@master-1'
  k8s-workers: 'L@'
# salt-ssh does not evaluate `nodegroups` against the roster
ssh_list_nodegroups:
  k8s-masters:
    - master-1
  k8s-workers: []
roster_file: /etc/salt/roster
EOF

if [[ "${mode}" == "ssh" ]]; then
  sed -i 's/transport: minion/transport: ssh/' "${pillar_file}"
  sed -i '/kube_proxy:/,/managed_by:/s/managed_by: kubeadm/managed_by: external/' \
    "${pillar_file}"

  install -d -m 0700 /root/.ssh
  if [[ ! -f /root/.ssh/kitchen ]]; then
    ssh-keygen -q -t ed25519 -N '' -f /root/.ssh/kitchen
  fi
  cp /root/.ssh/kitchen.pub /root/.ssh/authorized_keys
  chmod 0600 /root/.ssh/authorized_keys
  # Orchestrated salt.state (ssh: True) runs without -i, so the host key
  # must already be known
  ssh-keygen -R 127.0.0.1 >/dev/null 2>&1 || true
  ssh-keyscan -t ed25519 127.0.0.1 >>/root/.ssh/known_hosts 2>/dev/null

  # salt-ssh ships modules/states/utils/... to the target, but not
  # _serializers, which the containerd formula needs (containerd_toml).
  # Workaround: put the serializer on the target and point the salt-ssh
  # minion opts at it.
  ssh_ext_dir=/srv/salt-ssh-ext/serializers
  install -d "${ssh_ext_dir}"
  install -m 0644 /tmp/kitchen/srv/salt/_serializers/*.py "${ssh_ext_dir}/"
  # onedir packages ship `user: salt`; salt-run drops to that user, so the
  # orchestrated salt-ssh calls could not read root's roster key/known_hosts
  cat >>"${master_config}" <<EOF
user: root
ssh_minion_opts:
  serializers_dirs:
    - ${ssh_ext_dir}
EOF
  cat >/etc/salt/roster <<'EOF'
master-1:
  host: 127.0.0.1
  user: root
  priv: /root/.ssh/kitchen
  sudo: false
  tty: false
EOF
else
  cat >/etc/salt/minion.d/kitchen.conf <<'EOF'
master: 127.0.0.1
id: master-1
EOF
fi

cat >/etc/haproxy/haproxy.cfg <<'EOF'
global
  daemon

defaults
  mode tcp
  timeout connect 5s
  timeout client 5m
  timeout server 5m

frontend kubernetes_api
  bind 127.0.0.2:7443
  default_backend kubernetes_api_backend

backend kubernetes_api_backend
  server control_plane 127.0.0.1:6443
EOF

pkill -f '[s]alt-master' 2>/dev/null || true
salt-master -d -c /etc/salt

if [[ "${mode}" == "minion" ]]; then
  systemctl restart salt-minion
  for _attempt in $(seq 1 30); do
    if salt --out=json master-1 test.ping 2>/dev/null | grep -q true; then
      break
    fi
    sleep 1
  done
  salt --out=json master-1 test.ping | grep -q true
  salt master-1 saltutil.sync_all
else
  systemctl restart ssh
  salt-ssh -i --out=json master-1 test.ping | grep -q true
fi

salt-run saltutil.sync_runners
# orch.kubeadm.* uses the master-side kubeadm_orch states.
salt-run saltutil.sync_states
systemctl restart haproxy
