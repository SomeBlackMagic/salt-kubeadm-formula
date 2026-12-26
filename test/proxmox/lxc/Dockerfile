# syntax=docker/dockerfile:1
#
# Builder for the Debian 13 (trixie) LXC template of the stand's lb-1
# container (salt-master + haproxy, kitchen.terraform.yml). Use ./run.sh,
# which builds this image and runs it with the output directory mounted at
# /out. The VM image has its own builder (test/proxmox/qcow).
#
# Template contents:
#   - official Proxmox debian-13-standard template (sha512 from the catalog)
#   - Salt onedir (salt-master, salt-ssh) pinned to SALT_VERSION
#   - haproxy, openssh-server
#   - salt-master and haproxy disabled: the stand writes their config first
#   - apt timers masked (no apt/dpkg lock races)
#   - test SSH key (test/ssh/kitchen_ed25519.pub) in root's authorized_keys
#
# The rootfs is customised in a chroot with /proc mounted (run.sh grants
# CAP_SYS_ADMIN for that); service starts are blocked with policy-rc.d.
FROM debian:trixie

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates zstd \
 && rm -rf /var/lib/apt/lists/*

ENV APLINFO_URL=https://download.proxmox.com/images/aplinfo-pve-9.dat \
    IMAGES_URL=https://download.proxmox.com/images \
    BASE_PACKAGE=debian-13-standard \
    BASE_FILE= \
    SALT_REPO_URL=https://packages.broadcom.com/artifactory/saltproject-deb \
    SALT_KEY_URL=https://packages.broadcom.com/artifactory/api/security/keypair/SaltProjectKey/public \
    SALT_VERSION= \
    NAME= \
    OUT_UID=0 \
    OUT_GID=0

# --- build script ------------------------------------------------------------
COPY --chmod=0755 <<'EOF' /usr/local/bin/build-template
#!/usr/bin/env bash
set -euo pipefail

log() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

[[ -d /out ]] || die "mount the output directory at /out"
[[ "${SALT_VERSION}" =~ ^[0-9]{4}\.[0-9]+$ ]] \
  || die "SALT_VERSION must look like 3008.5 or 3006.30, got '${SALT_VERSION}'"
NAME="${NAME:-debian-13-salt-lb-${SALT_VERSION//./-}}"

cache=/out/.cache
out="/out/${NAME}.tar.zst"
# The rootfs stays inside the builder (root-owned files, device nodes).
rootfs=/work/rootfs
mkdir -p "${cache}" "${rootfs}"
trap 'umount "${rootfs}/proc" 2>/dev/null || true; rm -f "${out}.part"; chown -R "${OUT_UID}:${OUT_GID}" "${cache}"' EXIT

# --- base template -------------------------------------------------------------
log "Reading the Proxmox template catalog"
curl -fsSL -o "${cache}/aplinfo.dat" "${APLINFO_URL}"
entry="$(awk -v pkg="${BASE_PACKAGE}" -v file="${BASE_FILE}" '
  BEGIN { RS = "" }
  $0 ~ "Package: " pkg "\n" && $0 ~ "Architecture: amd64\n" {
    location = ""; sum = ""
    n = split($0, lines, "\n")
    for (i = 1; i <= n; i++) {
      if (lines[i] ~ /^Location: /) location = substr(lines[i], 11)
      if (lines[i] ~ /^sha512sum: /) sum = substr(lines[i], 12)
    }
    base = location; sub(/.*\//, "", base)
    if (file == "" || base == file) last = location " " sum
  }
  END { print last }' "${cache}/aplinfo.dat")"
read -r location sha512 <<<"${entry}"
[[ -n "${location:-}" && -n "${sha512:-}" ]] \
  || die "no amd64 ${BASE_FILE:-${BASE_PACKAGE}} in ${APLINFO_URL}"
base="$(basename "${location}")"

log "Downloading ${base}"
since=(); [[ -f "${cache}/${base}" ]] && since=(-z "${cache}/${base}")
curl -fL --progress-bar "${since[@]}" -o "${cache}/${base}" "${IMAGES_URL}/${location}"
printf '%s  %s\n' "${sha512}" "${cache}/${base}" | sha512sum -c - \
  || die "checksum mismatch"

log "Unpacking ${base}"
tar --zstd --numeric-owner --xattrs --xattrs-include='*' -xpf "${cache}/${base}" -C "${rootfs}"

# --- chroot preparation ----------------------------------------------------------
created_nodes=()
for spec in null:1:3 zero:1:5 random:1:8 urandom:1:9; do
  IFS=: read -r node major minor <<<"${spec}"
  if [[ ! -e "${rootfs}/dev/${node}" ]]; then
    mkdir -p "${rootfs}/dev"
    mknod -m 0666 "${rootfs}/dev/${node}" c "${major}" "${minor}"
    created_nodes+=("${rootfs}/dev/${node}")
  fi
done
resolv="${rootfs}/etc/resolv.conf"
resolv_backup=""
if [[ -e "${resolv}" || -L "${resolv}" ]]; then
  resolv_backup="${rootfs}/etc/.resolv.conf.build"
  mv "${resolv}" "${resolv_backup}"
fi
cp /etc/resolv.conf "${resolv}"
# The Salt onedir finds its bundled libs (libtinfow.so.6, ...) through an
# $ORIGIN rpath, which ld.so resolves via /proc/self/exe.
mkdir -p "${rootfs}/proc"
mount -t proc proc "${rootfs}/proc" \
  || die "cannot mount /proc in the chroot (run via run.sh: needs CAP_SYS_ADMIN)"
printf '#!/bin/sh\nexit 101\n' >"${rootfs}/usr/sbin/policy-rc.d"
chmod 0755 "${rootfs}/usr/sbin/policy-rc.d"

in_root() { chroot "${rootfs}" /usr/bin/env -i \
  PATH=/usr/sbin:/usr/bin:/sbin:/bin DEBIAN_FRONTEND=noninteractive \
  HOME=/root LC_ALL=C "$@"; }

# --- customisation ---------------------------------------------------------------
log "Installing Salt ${SALT_VERSION}, haproxy and openssh-server"
mkdir -p "${rootfs}/etc/apt/keyrings" "${rootfs}/etc/apt/preferences.d"
curl -fsSL "${SALT_KEY_URL}" -o "${rootfs}/etc/apt/keyrings/salt-archive-keyring.asc"
grep -q 'BEGIN PGP PUBLIC KEY BLOCK' "${rootfs}/etc/apt/keyrings/salt-archive-keyring.asc" \
  || die "unexpected Salt repository key"
cat >"${rootfs}/etc/apt/sources.list.d/salt.sources" <<SOURCES
Types: deb
URIs: ${SALT_REPO_URL}
Suites: stable
Components: main
Signed-By: /etc/apt/keyrings/salt-archive-keyring.asc
SOURCES
cat >"${rootfs}/etc/apt/preferences.d/salt-pin-1001" <<PIN
Package: salt-*
Pin: version ${SALT_VERSION}*
Pin-Priority: 1001
PIN

in_root apt-get update
in_root apt-get install -y --no-install-recommends \
  salt-master salt-ssh haproxy openssh-server
if in_root dpkg -s unattended-upgrades >/dev/null 2>&1; then
  in_root apt-get purge -y unattended-upgrades
fi
in_root systemctl disable salt-master haproxy
# machine-id is emptied below, so systemd runs `preset-all` on the first boot
# and Debian's default preset (enable *) would turn the services back on.
mkdir -p "${rootfs}/etc/systemd/system-preset"
printf 'disable salt-master.service\ndisable haproxy.service\n' \
  >"${rootfs}/etc/systemd/system-preset/10-kitchen.preset"
in_root systemctl mask apt-daily.timer apt-daily-upgrade.timer \
  apt-daily.service apt-daily-upgrade.service
in_root systemctl enable ssh
# Test SSH key (test/ssh/kitchen_ed25519.pub, mounted by run.sh) for root.
[[ -s /build/authorized_keys ]] || die "mount the SSH public key at /build/authorized_keys"
install -d -m 0700 "${rootfs}/root/.ssh"
install -m 0600 /build/authorized_keys "${rootfs}/root/.ssh/authorized_keys"
in_root salt-master --version | grep -qw "${SALT_VERSION}" \
  || die "salt-master is not ${SALT_VERSION}"

# --- cleanup ---------------------------------------------------------------------
in_root apt-get clean
rm -rf "${rootfs}"/var/lib/apt/lists/* "${rootfs}/usr/sbin/policy-rc.d"
rm -f "${resolv}"
if [[ -n "${resolv_backup}" ]]; then
  mv "${resolv_backup}" "${resolv}"
fi
for node in "${created_nodes[@]}"; do
  rm -f "${node}"
done
umount "${rootfs}/proc"
: >"${rootfs}/etc/machine-id"
rm -f "${rootfs}/var/lib/dbus/machine-id"

log "Writing ${NAME}.tar.zst"
tar --numeric-owner --xattrs --xattrs-include='*' -C "${rootfs}" -cf - . \
  | zstd -q -T0 -19 -o "${out}.part"
mv -f "${out}.part" "${out}"
chown "${OUT_UID}:${OUT_GID}" "${out}"
log "Done: ${NAME}.tar.zst ($(du -h "${out}" | cut -f1))"
EOF

WORKDIR /out
ENTRYPOINT ["/usr/local/bin/build-template"]
