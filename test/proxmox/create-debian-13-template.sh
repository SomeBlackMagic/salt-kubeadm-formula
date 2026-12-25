#!/usr/bin/env bash
# Build a Debian 13 (trixie) cloud-init template on a Proxmox VE node for
# test-kitchen (`kitchen.yml`, driver: proxmox).
#
# Run as root ON THE PROXMOX NODE, once per Salt version under test:
#   SSH_PUBKEY=/root/kitchen.pub SALT_VERSION=3008.5  bash create-debian-13-template.sh
#   SSH_PUBKEY=/root/kitchen.pub SALT_VERSION=3006.30 bash create-debian-13-template.sh
#
# What the template gets:
#   - official Debian 13 "generic" cloud image (checksum verified)
#   - qemu-guest-agent (kitchen-proxmox reads the VM IP through it)
#   - unattended-upgrades removed and apt timers masked, so apt/dpkg locks do
#     not race with the formula's package states
#   - Salt (onedir packages: salt-minion, salt-master, salt-ssh) pinned to
#     SALT_VERSION, services disabled. kitchen-salt detects the installed
#     `salt-call` and skips bootstrapping.
#   - cloud-init user `kitchen` with your SSH key and passwordless sudo
#   - console (tty1 + ttyS0) autologin as root; the first console shell per
#     boot follows `journalctl -f` (Ctrl+C drops to the shell, not restarted
#     until the next boot)
#   - DHCP networking, 20G disk, serial console
#
# Configuration (environment variables, defaults in brackets):
#   SSH_PUBKEY    (required)             public key file to inject
#   SALT_VERSION  [empty = no Salt]      e.g. 3008.5, 3006.30
#   NAME          [debian-13-salt-<ver with dashes> | debian-13-cloudinit]
#                                        must match template_name in kitchen.yml
#   VMID          [next free id]         template VM id
#   STORAGE       [local-lvm]            storage for the disk and cloud-init drive
#   BRIDGE        [vmbr0]
#   DISK_SIZE     [20G]
#   CI_USER       [kitchen]              must match transport.username
#   WORKDIR       [/var/tmp/kitchen-template]
#   FORCE         [0]                    1 = replace an existing template with NAME/VMID
#   CONSOLE_JOURNAL [1]                  0 = no console autologin / journal follow
set -euo pipefail

# Non-interactive SSH sessions may come without the sbin dirs (qm, pvesm live there)
export PATH="/usr/local/sbin:/usr/sbin:/sbin:${PATH}"

SSH_PUBKEY="${SSH_PUBKEY:?set SSH_PUBKEY to the public key file to inject}"
SALT_VERSION="${SALT_VERSION:-}"
if [[ -n "${SALT_VERSION}" ]]; then
  NAME="${NAME:-debian-13-salt-${SALT_VERSION//./-}}"
else
  NAME="${NAME:-debian-13-cloudinit}"
fi
VMID="${VMID:-}"
STORAGE="${STORAGE:-local-lvm}"
BRIDGE="${BRIDGE:-vmbr0}"
DISK_SIZE="${DISK_SIZE:-20G}"
CI_USER="${CI_USER:-kitchen}"
IMAGE_BASE="${IMAGE_BASE:-https://cloud.debian.org/images/cloud/trixie/latest}"
IMAGE_FILE="${IMAGE_FILE:-debian-13-generic-amd64.qcow2}"
WORKDIR="${WORKDIR:-/var/tmp/kitchen-template}"
FORCE="${FORCE:-0}"
CONSOLE_JOURNAL="${CONSOLE_JOURNAL:-1}"

SALT_REPO_URL="https://packages.broadcom.com/artifactory/saltproject-deb"
SALT_KEY_URL="https://packages.broadcom.com/artifactory/api/security/keypair/SaltProjectKey/public"

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

# --- preflight ---------------------------------------------------------------
[[ "${EUID}" -eq 0 ]] || die "run as root on the Proxmox node"
if ! command -v qm >/dev/null || [[ ! -d /etc/pve ]]; then
  die "qm or /etc/pve not found on $(hostname -f): this must run on a Proxmox VE node"
fi
[[ -s "${SSH_PUBKEY}" ]] || die "SSH public key file not found or empty: ${SSH_PUBKEY}"
grep -qE '^(ssh-|ecdsa-)' "${SSH_PUBKEY}" || die "${SSH_PUBKEY} does not look like a public key"
[[ -z "${SALT_VERSION}" || "${SALT_VERSION}" =~ ^[0-9]{4}\.[0-9]+$ ]] \
  || die "SALT_VERSION must look like 3008.5 or 3006.30, got '${SALT_VERSION}'"
pvesm status --storage "${STORAGE}" >/dev/null 2>&1 || die "storage '${STORAGE}' not found"
ip link show "${BRIDGE}" >/dev/null 2>&1 || die "bridge '${BRIDGE}' not found"

if ! command -v virt-customize >/dev/null; then
  log "Installing libguestfs-tools (virt-customize)"
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq libguestfs-tools
fi

# An existing VM with the same name would make template lookup by name ambiguous
existing_ids=$(pvesh get /cluster/resources --type vm --output-format json \
  | python3 -c 'import json,sys; n=sys.argv[1]; print(" ".join(str(v["vmid"]) for v in json.load(sys.stdin) if v.get("name")==n))' "${NAME}")
[[ -n "${VMID}" ]] && qm status "${VMID}" >/dev/null 2>&1 && existing_ids="${existing_ids} ${VMID}"
for id in $(tr ' ' '\n' <<<"${existing_ids}" | sort -u); do
  if [[ "${FORCE}" == "1" ]]; then
    log "Destroying existing VM ${id}"
    qm destroy "${id}" --purge
  else
    die "VM ${id} ('${NAME}' or VMID ${VMID}) already exists (set FORCE=1 to replace it)"
  fi
done
VMID="${VMID:-$(pvesh get /cluster/nextid)}"

# --- image -------------------------------------------------------------------
mkdir -p "${WORKDIR}"
cd "${WORKDIR}"

log "Downloading ${IMAGE_FILE}"
curl -fsSL -o SHA512SUMS "${IMAGE_BASE}/SHA512SUMS"
curl -fL --progress-bar -z "${IMAGE_FILE}" -o "${IMAGE_FILE}" "${IMAGE_BASE}/${IMAGE_FILE}"
grep " ${IMAGE_FILE}\$" SHA512SUMS | sha512sum -c - || die "checksum mismatch"

work_image="${NAME}.qcow2"
cp --sparse=always "${IMAGE_FILE}" "${work_image}"

customize=(
  --install 'qemu-guest-agent,curl,ca-certificates,gnupg'
  # --uninstall fails when the package is absent (not shipped in every image)
  --run-command 'if dpkg -s unattended-upgrades >/dev/null 2>&1; then DEBIAN_FRONTEND=noninteractive apt-get purge -y unattended-upgrades; fi'
  --run-command 'systemctl mask apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service'
  --run-command 'systemctl enable qemu-guest-agent || true'
)

if [[ -n "${SALT_VERSION}" ]]; then
  customize+=(
    --mkdir /etc/apt/keyrings
    --run-command "curl -fsSL '${SALT_KEY_URL}' -o /etc/apt/keyrings/salt-archive-keyring.asc"
    --run-command "grep -q 'BEGIN PGP PUBLIC KEY BLOCK' /etc/apt/keyrings/salt-archive-keyring.asc"
    --write "/etc/apt/sources.list.d/salt.sources:Types: deb
URIs: ${SALT_REPO_URL}
Suites: stable
Components: main
Signed-By: /etc/apt/keyrings/salt-archive-keyring.asc
"
    --write "/etc/apt/preferences.d/salt-pin-1001:Package: salt-*
Pin: version ${SALT_VERSION}*
Pin-Priority: 1001
"
    --run-command 'apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y salt-minion salt-master salt-ssh'
    --run-command 'systemctl disable salt-minion salt-master || true'
    --run-command "salt-call --version | grep -qw '${SALT_VERSION}'"
  )
fi

if [[ "${CONSOLE_JOURNAL}" == "1" ]]; then
  # Console autologin (VGA tty1 and serial ttyS0) ...
  read -r -d '' getty_tty1 <<'EOF' || true
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root --noclear %I $TERM
EOF
  read -r -d '' getty_serial <<'EOF' || true
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root --keep-baud 115200,57600,38400,9600 - $TERM
EOF
  # ... and a once-per-boot journal follow, sourced at the very end of
  # /root/.bashrc. Ctrl+C stops journalctl and leaves the shell; the marker
  # in /run (tmpfs) keeps it from starting again on re-login until reboot.
  read -r -d '' journal_follow <<'EOF' || true
# Follow the journal on the first interactive console login per boot.
case "$-" in *i*) ;; *) return 0 2>/dev/null || exit 0 ;; esac
__console_tty="$(tty 2>/dev/null)"
case "${__console_tty}" in
  /dev/tty1|/dev/ttyS0)
    __journal_marker="/run/console-journal.${__console_tty##*/}"
    if [ ! -e "${__journal_marker}" ]; then
      : >"${__journal_marker}"
      echo "Following the system journal - press Ctrl+C for the shell."
      journalctl --follow --lines=100 --no-pager --output=short-precise
    fi
    unset __journal_marker
    ;;
esac
unset __console_tty
EOF
  customize+=(
    --mkdir /etc/systemd/system/getty@tty1.service.d
    --write "/etc/systemd/system/getty@tty1.service.d/autologin.conf:${getty_tty1}"
    --mkdir /etc/systemd/system/serial-getty@ttyS0.service.d
    --write "/etc/systemd/system/serial-getty@ttyS0.service.d/autologin.conf:${getty_serial}"
    --write "/usr/local/lib/console-journal.sh:${journal_follow}"
    --append-line '/root/.bashrc:[ -r /usr/local/lib/console-journal.sh ] && . /usr/local/lib/console-journal.sh'
  )
fi

customize+=(
  --run-command 'apt-get clean && rm -rf /var/lib/apt/lists/*'
  --truncate /etc/machine-id
  --delete /var/lib/dbus/machine-id
)

log "Customizing image${SALT_VERSION:+ (Salt ${SALT_VERSION})}"
virt-customize -a "${work_image}" "${customize[@]}"

# --- VM ----------------------------------------------------------------------
log "Creating VM ${VMID} (${NAME})"
qm create "${VMID}" \
  --name "${NAME}" \
  --ostype l26 \
  --machine q35 \
  --cpu host \
  --cores 2 \
  --memory 2048 \
  --net0 "virtio,bridge=${BRIDGE}" \
  --scsihw virtio-scsi-single \
  --scsi0 "${STORAGE}:0,import-from=${WORKDIR}/${work_image},discard=on,ssd=1,iothread=1" \
  --ide2 "${STORAGE}:cloudinit" \
  --boot order=scsi0 \
  --serial0 socket \
  --vga serial0 \
  --agent enabled=1,fstrim_cloned_disks=1 \
  --ciuser "${CI_USER}" \
  --sshkeys "${SSH_PUBKEY}" \
  --ipconfig0 ip=dhcp \
  --description "test-kitchen template for salt-kubeadm-formula${SALT_VERSION:+, Salt ${SALT_VERSION}} (built $(date -u +%F))"

qm disk resize "${VMID}" scsi0 "${DISK_SIZE}"

log "Converting VM ${VMID} to template"
qm template "${VMID}"

rm -f "${work_image}"
log "Done: template '${NAME}' (VMID ${VMID}) on storage '${STORAGE}'"