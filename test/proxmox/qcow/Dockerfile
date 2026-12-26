# syntax=docker/dockerfile:1
#
# Builder for the Debian 13 (trixie) VM image (qcow2) used by the Proxmox VM
# templates (kitchen.yml, kitchen.terraform.yml). Use ./run.sh, which builds
# this image and runs it with the output directory mounted at /out. The LXC
# template for lb-1 has its own builder (test/proxmox/lxc).
#
# Image contents:
#   - official Debian 13 "generic" cloud image (checksum verified)
#   - qemu-guest-agent (kitchen-proxmox reads the VM IP through it)
#   - unattended-upgrades removed, apt timers masked (no apt/dpkg lock races)
#   - Salt onedir (salt-minion, salt-master, salt-ssh) pinned to SALT_VERSION,
#     services disabled; kitchen-salt sees salt-call and skips bootstrapping
#   - VGA console at 1280x800 (video=), for noVNC
#   - console (tty1 + ttyS0) autologin as root; every console login follows
#     `journalctl -f` (Ctrl+C = shell; CONSOLE_JOURNAL=0 disables it)
#   - virtual disk grown to DISK_SIZE (cloud-init grows the root fs on boot)
#   - user kitchen (sudo NOPASSWD) with the test SSH key test/ssh/kitchen_ed25519.pub
FROM debian:trixie

ENV DEBIAN_FRONTEND=noninteractive
# linux-image-amd64: supermin builds the libguestfs appliance from the kernel
# installed in the container, not from the host one.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      libguestfs-tools linux-image-amd64 qemu-utils curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*

ENV LIBGUESTFS_BACKEND=direct \
    IMAGE_BASE=https://cloud.debian.org/images/cloud/trixie/latest \
    IMAGE_FILE=debian-13-generic-amd64.qcow2 \
    SALT_REPO_URL=https://packages.broadcom.com/artifactory/saltproject-deb \
    SALT_KEY_URL=https://packages.broadcom.com/artifactory/api/security/keypair/SaltProjectKey/public \
    SALT_VERSION= \
    NAME= \
    DISK_SIZE=20G \
    CONSOLE_JOURNAL=1 \
    OUT_UID=0 \
    OUT_GID=0

# --- files uploaded into the image ------------------------------------------
COPY <<'EOF' /build/files/getty-tty1-autologin.conf
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root --noclear %I $TERM
EOF

COPY <<'EOF' /build/files/serial-getty-ttyS0-autologin.conf
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root --keep-baud 115200,57600,38400,9600 - $TERM
EOF

# Sourced at the end of /root/.bashrc.
COPY <<'EOF' /build/files/console-journal.sh
# Follow the journal on every console login (tty1 = noVNC, ttyS0 = xterm.js).
# Ctrl+C stops it and leaves the shell; `exit` / Ctrl+D ends the session, the
# getty logs root in again and the journal comes back.
case "$-" in *i*) ;; *) return 0 2>/dev/null || exit 0 ;; esac
case "$(tty 2>/dev/null)" in
  /dev/tty1|/dev/ttyS0)
    echo "Following the system journal: Ctrl+C = shell, exit/Ctrl+D = back to the journal."
    journalctl --follow --lines=100 --no-pager --output=short-precise
    ;;
esac
EOF

# --- build script ------------------------------------------------------------
COPY --chmod=0755 <<'EOF' /usr/local/bin/build-image
#!/usr/bin/env bash
set -euo pipefail

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[[ -d /out ]] || die "mount the output directory at /out"
[[ -z "${SALT_VERSION}" || "${SALT_VERSION}" =~ ^[0-9]{4}\.[0-9]+$ ]] \
  || die "SALT_VERSION must look like 3008.5 or 3006.30, got '${SALT_VERSION}'"
if [[ -z "${NAME}" ]]; then
  if [[ -n "${SALT_VERSION}" ]]; then
    NAME="debian-13-salt-${SALT_VERSION//./-}"
  else
    NAME="debian-13-cloudinit"
  fi
fi

cache=/out/.cache
out="/out/${NAME}.qcow2"
work="${cache}/${NAME}.qcow2.tmp"
mkdir -p "${cache}"
trap 'rm -f "${work}" "${out}.part"; chown -R "${OUT_UID}:${OUT_GID}" "${cache}"' EXIT

log "Downloading ${IMAGE_FILE}"
cd "${cache}"
curl -fsSL -o SHA512SUMS "${IMAGE_BASE}/SHA512SUMS"
since=(); [[ -f "${IMAGE_FILE}" ]] && since=(-z "${IMAGE_FILE}")
curl -fL --progress-bar "${since[@]}" -o "${IMAGE_FILE}" "${IMAGE_BASE}/${IMAGE_FILE}"
grep " ${IMAGE_FILE}\$" SHA512SUMS | sha512sum -c - || die "checksum mismatch"
cp --sparse=always "${IMAGE_FILE}" "${work}"

customize=(
  --install 'qemu-guest-agent,curl,ca-certificates,gnupg'
  # --uninstall fails when the package is absent (not shipped in every image)
  --run-command 'if dpkg -s unattended-upgrades >/dev/null 2>&1; then DEBIAN_FRONTEND=noninteractive apt-get purge -y unattended-upgrades; fi'
  --run-command 'systemctl mask apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service'
  --run-command 'systemctl enable qemu-guest-agent || true'
)

# Test SSH key (test/ssh/kitchen_ed25519.pub, mounted by run.sh) for the
# kitchen user: the image is reachable even without the cloud-init key.
[[ -s /build/authorized_keys ]] || die "mount the SSH public key at /build/authorized_keys"
customize+=(
  --run-command 'id kitchen >/dev/null 2>&1 || useradd -m -s /bin/bash -G sudo kitchen'
  --write '/etc/sudoers.d/90-kitchen:kitchen ALL=(ALL) NOPASSWD:ALL
'
  --chmod 0440:/etc/sudoers.d/90-kitchen
  --ssh-inject kitchen:file:/build/authorized_keys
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
    # machine-id is truncated at the end, so systemd runs `preset-all` on the
    # first boot and Debian's default preset (enable *) would re-enable them.
    --mkdir /etc/systemd/system-preset
    --write '/etc/systemd/system-preset/10-kitchen.preset:disable salt-minion.service
disable salt-master.service
'
    --run-command "salt-call --version | grep -qw '${SALT_VERSION}'"
  )
fi

if [[ "${CONSOLE_JOURNAL}" == "1" ]]; then
  customize+=(
    --mkdir /etc/systemd/system/getty@tty1.service.d
    --upload /build/files/getty-tty1-autologin.conf:/etc/systemd/system/getty@tty1.service.d/autologin.conf
    --mkdir /etc/systemd/system/serial-getty@ttyS0.service.d
    --upload /build/files/serial-getty-ttyS0-autologin.conf:/etc/systemd/system/serial-getty@ttyS0.service.d/autologin.conf
    --upload /build/files/console-journal.sh:/usr/local/lib/console-journal.sh
    --append-line '/root/.bashrc:[ -r /usr/local/lib/console-journal.sh ] && . /usr/local/lib/console-journal.sh'
  )
fi

# Larger text console on the VGA screen (noVNC): the default 640x480 fits
# little journal output.
customize+=(
  --mkdir /etc/default/grub.d
  --write '/etc/default/grub.d/90-kitchen-video.cfg:GRUB_CMDLINE_LINUX="${GRUB_CMDLINE_LINUX} video=1280x800"
'
  --run-command 'update-grub'
)

customize+=(
  --run-command 'apt-get clean && rm -rf /var/lib/apt/lists/*'
  --truncate /etc/machine-id
  --delete /var/lib/dbus/machine-id
)

log "Customizing image${SALT_VERSION:+ (Salt ${SALT_VERSION})}"
virt-customize -a "${work}" "${customize[@]}"

log "Resizing virtual disk to ${DISK_SIZE}"
qemu-img resize "${work}" "${DISK_SIZE}"

log "Writing ${NAME}.qcow2"
qemu-img convert -O qcow2 -c "${work}" "${out}.part"
mv -f "${out}.part" "${out}"
chown "${OUT_UID}:${OUT_GID}" "${out}"
log "Done: ${NAME}.qcow2 ($(du -h "${out}" | cut -f1))"
EOF

WORKDIR /out
ENTRYPOINT ["/usr/local/bin/build-image"]