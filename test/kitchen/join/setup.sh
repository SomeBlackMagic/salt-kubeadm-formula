#!/usr/bin/env bash
# Salt wiring of the multi-node stand; run as root by
# test/kitchen/join/stand.sh, with the payload unpacked in /srv/kitchen-stand.
# lb-1 (LXC) is the salt-master and the apiserver load balancer (haproxy
# *:7443 -> master-1:6443); the VMs are minions / salt-ssh targets.
#
#   setup.sh master  <minion|ssh> <lb-ip> <id>=<ip>...    (on lb-1)
#   setup.sh node    <minion|ssh> <id> <lb-ip> [<pubkey>] (on every VM)
#   setup.sh connect <minion|ssh> <id>...                 (on lb-1)
set -euo pipefail

action="${1:?usage: setup.sh <master|node|connect> <minion|ssh> ...}"
mode="${2:?usage: setup.sh <master|node|connect> <minion|ssh> ...}"
shift 2

stand=/srv/kitchen-stand
salt_root=/opt/saltstack/salt
master_config=/etc/salt/master.d/kitchen.conf
pillar_file="${stand}/pillar/default.sls"
ssh_ext_dir=/srv/salt-ssh-ext/serializers

if [[ "${mode}" != "minion" && "${mode}" != "ssh" ]]; then
  echo "unsupported transport: ${mode}" >&2
  exit 2
fi

for command in salt salt-master salt-run salt-ssh salt-call; do
  ln -sfn "${salt_root}/${command}" "/usr/local/bin/${command}"
done

setup_master() {
  local lb_ip="${1:?lb ip}"
  shift
  local -a ids=() workers=()
  local entry id ip master_ip=''

  # Preinstalled in the lb-1 template (test/proxmox/lxc).
  if ! command -v haproxy >/dev/null; then
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq haproxy >/dev/null
  fi

  sed -i "s/@LB_IP@/${lb_ip}/" "${pillar_file}"
  if [[ "${mode}" == "ssh" ]]; then
    sed -i 's/transport: minion/transport: ssh/' "${pillar_file}"
  fi

  for entry in "$@"; do
    id="${entry%%=*}"
    ids+=("${id}")
    [[ "${id}" == worker-* ]] && workers+=("${id}")
    [[ "${id}" == master-1 ]] && master_ip="${entry#*=}"
  done
  : "${master_ip:?no master-1=<ip> entry}"

  mkdir -p /etc/salt/master.d /var/run/salt/master
  {
    echo 'interface: 0.0.0.0'
    echo '# console log of the systemd unit -> journal (journalctl -u salt-master)'
    echo 'log_level: info'
    echo 'auto_accept: true'
    echo 'file_roots:'
    echo '  base:'
    echo "    - ${stand}/salt"
    echo 'pillar_roots:'
    echo '  base:'
    echo "    - ${stand}/pillar"
    echo 'nodegroups:'
    echo "  k8s-masters: 'L@master-1'"
    echo "  k8s-workers: 'L@$(IFS=,; echo "${workers[*]}")'"
    echo '# salt-ssh does not evaluate nodegroups against the roster'
    echo 'ssh_list_nodegroups:'
    echo '  k8s-masters:'
    echo '    - master-1'
    echo '  k8s-workers:'
    for id in "${workers[@]}"; do
      echo "    - ${id}"
    done
    echo 'roster_file: /etc/salt/roster'
  } >"${master_config}"

  if [[ "${mode}" == "ssh" ]]; then
    install -d -m 0700 /root/.ssh
    if [[ ! -f /root/.ssh/kitchen ]]; then
      ssh-keygen -q -t ed25519 -N '' -f /root/.ssh/kitchen
    fi
    # onedir packages ship `user: salt`; salt-run drops to that user, so the
    # orchestrated salt-ssh calls could not read root's roster key.
    cat >>"${master_config}" <<EOF
user: root
ssh_minion_opts:
  serializers_dirs:
    - ${ssh_ext_dir}
EOF
    : >/etc/salt/roster
    for entry in "$@"; do
      id="${entry%%=*}"
      ip="${entry#*=}"
      cat >>/etc/salt/roster <<EOF
${id}:
  host: ${ip}
  user: root
  priv: /root/.ssh/kitchen
  sudo: false
  tty: false
EOF
    done
  fi

  cat >/etc/haproxy/haproxy.cfg <<EOF
global
  daemon

defaults
  mode tcp
  timeout connect 5s
  timeout client 5m
  timeout server 5m

frontend kubernetes_api
  bind *:7443
  default_backend kubernetes_api_backend

backend kubernetes_api_backend
  server control_plane ${master_ip}:6443
EOF
  systemctl enable haproxy >/dev/null 2>&1
  systemctl restart haproxy

  # Under systemd (packaged unit, foreground) the console log lands in the
  # journal: journalctl -u salt-master -f
  systemctl enable salt-master >/dev/null 2>&1
  systemctl restart salt-master
}

setup_node() {
  local id="${1:?minion id}" lb_ip="${2:?lb ip}" pubkey="${3:-}"

  if [[ "${mode}" == "ssh" ]]; then
    : "${pubkey:?ssh mode needs the master root public key}"
    install -d -m 0700 /root/.ssh
    touch /root/.ssh/authorized_keys
    chmod 0600 /root/.ssh/authorized_keys
    grep -qxF "${pubkey}" /root/.ssh/authorized_keys \
      || printf '%s\n' "${pubkey}" >>/root/.ssh/authorized_keys
    # salt-ssh ships modules/states/utils, but not _serializers, which the
    # containerd formula needs (containerd_toml).
    install -d "${ssh_ext_dir}"
    install -m 0644 "${stand}"/salt/_serializers/*.py "${ssh_ext_dir}/"
  else
    mkdir -p /etc/salt/minion.d
    cat >/etc/salt/minion.d/kitchen.conf <<EOF
master: ${lb_ip}
id: ${id}
EOF
    systemctl enable --now salt-minion >/dev/null 2>&1
    systemctl restart salt-minion
  fi

  # Records argv of kubeadm processes and anything shaped like a bootstrap
  # token; run.sh stops it, InSpec asserts on the logs.
  install -d /tmp/kubeadm-acceptance
  cat >/usr/local/lib/kitchen-ps-sampler.sh <<'EOF'
#!/usr/bin/env bash
out=/tmp/kubeadm-acceptance
while :; do
  snapshot="$(ps -eo args=)"
  grep -E '[a-z0-9]{6}\.[a-z0-9]{16}' <<<"${snapshot}" >>"${out}/ps-tokens.log"
  grep -E '(^|/)kubeadm ' <<<"${snapshot}" >>"${out}/ps-kubeadm.log"
  sleep 0.2
done
EOF
  chmod 0755 /usr/local/lib/kitchen-ps-sampler.sh
  : >/tmp/kubeadm-acceptance/ps-tokens.log
  : >/tmp/kubeadm-acceptance/ps-kubeadm.log
  systemctl stop kitchen-ps-sampler 2>/dev/null || true
  systemctl reset-failed kitchen-ps-sampler 2>/dev/null || true
  systemd-run --quiet --unit kitchen-ps-sampler \
    /usr/local/lib/kitchen-ps-sampler.sh
}

connect() {
  local id

  if [[ "${mode}" == "ssh" ]]; then
    # Orchestrated salt.state (ssh: True) runs without -i, so the host keys
    # must already be known.
    while read -r id; do
      ssh-keygen -R "${id}" >/dev/null 2>&1 || true
    done < <(awk '/host:/ {print $2}' /etc/salt/roster)
    awk '/host:/ {print $2}' /etc/salt/roster \
      | xargs ssh-keyscan -t ed25519 >>/root/.ssh/known_hosts 2>/dev/null
    for id in "$@"; do
      salt-ssh --out=json "${id}" test.ping | grep -q true
    done
  else
    for id in "$@"; do
      for _attempt in $(seq 1 60); do
        if salt --out=json "${id}" test.ping 2>/dev/null | grep -q true; then
          break
        fi
        sleep 2
      done
      salt --out=json "${id}" test.ping | grep -q true
    done
    salt -L "$(IFS=,; echo "$*")" saltutil.sync_all >/dev/null
  fi

  salt-run saltutil.sync_runners >/dev/null
  # orch.kubeadm.* uses the master-side kubeadm_orch states.
  salt-run saltutil.sync_states >/dev/null
}

case "${action}" in
  master) setup_master "$@" ;;
  node) setup_node "$@" ;;
  connect) connect "$@" ;;
  *)
    echo "unknown action: ${action}" >&2
    exit 2
    ;;
esac
