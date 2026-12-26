# Proxmox test stand: setup and usage

A from-scratch guide: from an empty Proxmox VE to green `bootstrap*` and
`join*` runs. Everything below runs **on the workstation**, from the
repository root, unless stated otherwise. The Proxmox node itself only needs
API access (plus a one-time permission setup for the token).

## Contents

1. [What the stand is](#1-what-the-stand-is)
2. [Requirements](#2-requirements)
3. [Proxmox setup (once)](#3-proxmox-setup-once)
4. [Workstation setup (once)](#4-workstation-setup-once)
5. [Building the images](#5-building-the-images)
6. [Publishing the templates to Proxmox](#6-publishing-the-templates-to-proxmox)
7. [Running the tests](#7-running-the-tests)
8. [Manual stand and debugging](#8-manual-stand-and-debugging)
9. [Updating images, new Salt version](#9-updating-images-new-salt-version)
10. [Limitations and known pitfalls](#10-limitations-and-known-pitfalls)
11. [File map](#11-file-map)

---

## 1. What the stand is

Two acceptance suites, both on real VMs in Proxmox:

| Suite | Config | Driver | What it checks |
|---|---|---|---|
| `bootstrap`, `bootstrap-ssh` | `kitchen.yml` | kitchen-proxmox | one VM: salt-master and node `master-1` on the same host, `orch.kubeadm.bootstrap` runs a real `kubeadm init`, then `kubeadm.reset` |
| `join`, `join-ssh` | `kitchen.terraform.yml` | kitchen-terraform (OpenTofu) | multi-node stand, `orch.kubeadm.join-worker`: dry run, induced failure with rollback, batched join, idempotent rerun, labels |

The `-ssh` suffix is the same scenario with Salt reaching the nodes through
`salt-ssh` instead of minions.

`join` topology:

```
         workstation (kitchen, stand.sh, InSpec) ───── SSH ─────┐
                                                                │
  ┌──────────────────────── Proxmox, bridge vmbr0 (DHCP) ───────┼───────┐
  │                                                             ▼       │
  │  lb-1      LXC  salt-master + haproxy *:7443 ─┐   (root, test key)  │
  │                 run.sh, scenario logs         │                     │
  │                                               ▼                     │
  │  master-1  VM   kube-apiserver :6443   ◄── controlPlaneEndpoint     │
  │  worker-1  VM                               = <lb-1 IP>:7443        │
  │  worker-2  VM                          (kitchen + sudo, test key)   │
  └─────────────────────────────────────────────────────────────────────┘
```

How it is put together:

```
test/proxmox/qcow/run.sh ──► debian-13-salt-<ver>.qcow2 ─────┐
                                                             ├─► test/terraform/templates ──► Proxmox:
test/proxmox/lxc/run.sh  ──► debian-13-salt-lb-<ver>.tar.zst ┘     (OpenTofu)          VM template debian-13-salt-<ver>
                                                                                       vztmpl debian-13-salt-lb-<ver>.tar.zst
kitchen.yml           ── clones the VM template ──► bootstrap*
kitchen.terraform.yml ── test/terraform/join: 3 VM clones + lb-1 from the vztmpl ──► join*
```

Supported Salt version: **3008.5** (onedir). Other versions still appear in
the configs, but no images are built for them (see §10).

---

## 2. Requirements

### Workstation

| What | Why | Tested with |
|---|---|---|
| Docker with BuildKit (`docker buildx`) | image builds (`COPY <<EOF` in the Dockerfiles) | Docker 29, buildx 0.39 |
| `/dev/kvm` (recommended) | speeds up `virt-customize` for the qcow2 build; without it TCG is used, several times slower | |
| OpenTofu ≥ 1.6 (or Terraform) | `test/terraform/*` | OpenTofu 1.13 |
| Ruby + Bundler | test-kitchen, kitchen-salt, InSpec | Ruby 3.2 |
| `python3`, `ssh`, `ssh-keygen`, `curl`, `tar` | stand scripts | |
| `../salt-containerd-formula` | containerd formula, needed by both suites | or `CONTAINERD_FORMULA_PATH` |

**Network:** the workstation must reach the guests **directly over SSH**, on
the IPs they get from DHCP on the Proxmox bridge. If the bridge is an
isolated or NAT network (e.g. `10.10.10.0/24` without ports), add a route to
it (WireGuard `AllowedIPs` + forwarding on the Proxmox side, etc.). Without
it `stand.sh` and InSpec cannot reach the machines.

### Proxmox

| What | Requirement |
|---|---|
| Version | PVE 9.x (tested). Needs the `import` content type (PVE ≥ 8.4) |
| Files datastore (`files_datastore`, default `local`) | content types `import` and `vztmpl` |
| Disk datastore (`vm_datastore`, `lb_datastore`, default `local-lvm`) | content types `images` and `rootdir` |
| Bridge (default `vmbr0`) | DHCP for the guests, guest internet access (apt, `dl.k8s.io`, Salt repo) |
| Nested virtualization | not needed, stand VMs are plain KVM guests |

If your datastores are named differently, pass the names as variables (§6,
§7).

---

## 3. Proxmox setup (once)

### 3.1. User and API token

On the PVE node, as root:

```bash
pveum user add kitchen@pve --comment "salt-kubeadm-formula test stand"
# privsep=0: the token inherits the user's permissions (simpler); otherwise
# grant the permissions to both the user and the token
pveum user token add kitchen@pve kitchen --privsep 0
# -> note the "value" (UUID): it is proxmox_token_secret, shown only once
```

### 3.2. Permissions

The token must be able to create/clone/delete VMs and CTs, read IPs through
the guest agent, allocate disks on the disk datastore, **upload files**
(`Datastore.AllocateTemplate`) to the files datastore, use the bridge, and
list nodes.

A setup with built-in roles (replace `local` / `local-lvm` / `vmbr0` with
yours). It covers the permissions the stand's working token had, but has not
been verified as a from-scratch recipe; if something fails with 403, check
the token permissions with the command below:

```bash
pveum acl modify /                       --users kitchen@pve --roles PVEVMAdmin
pveum acl modify /                       --users kitchen@pve --roles PVEAuditor
pveum acl modify /storage/local-lvm      --users kitchen@pve --roles PVEDatastoreUser
pveum acl modify /storage/local          --users kitchen@pve --roles PVEDatastoreAdmin
pveum acl modify /sdn/zones/localnetwork --users kitchen@pve --roles PVESDNUser
```

`PVEDatastoreAdmin` on the files datastore is there for
`Datastore.AllocateTemplate`: without it the `vztmpl`/`import` upload gets a
403, which the provider reports as a cryptic
`use of closed network connection`.

Check the token permissions (from the workstation):

```bash
curl -sk -H "Authorization: PVEAPIToken=kitchen@pve!kitchen=<secret>" \
  "https://<pve>:8006/api2/json/access/permissions?path=/storage/local" | python3 -m json.tool
```

### 3.3. Datastores

Make sure the files datastore has the `import` and `vztmpl` content types
enabled (Datacenter → Storage → `local` → Content, or
`pvesm set local --content iso,vztmpl,import,backup,snippets`).

---

## 4. Workstation setup (once)

### 4.1. Proxmox access: `kitchen.local.yml`

In the repository root (git-ignored; test-kitchen merges it on top of
`kitchen.yml`; `kitchen.terraform.yml` and `test/terraform/templates/run.sh`
read it too):

```yaml
driver:
  proxmox_url: https://pve.example.com:8006
  proxmox_token_id: kitchen@pve!kitchen
  proxmox_token_secret: 00000000-0000-0000-0000-000000000000
  # ssl_verify: false   # self-signed certificate
```

Instead of the file you can export `PROXMOX_URL`, `PROXMOX_TOKEN_ID`,
`PROXMOX_TOKEN_SECRET` (or, for OpenTofu directly, `PROXMOX_VE_ENDPOINT`,
`PROXMOX_VE_API_TOKEN="<id>=<secret>"`, `PROXMOX_VE_INSECURE=true`).
Credentials are never passed to OpenTofu as `-var` (they would end up on the
command line and in `ps`).

### 4.2. Test SSH key

A dedicated key pair for the stand only: `test/ssh/kitchen_ed25519{,.pub}`.
Both files are git-ignored (the key gives root on the test machines). It is
generated automatically on the first image build; manually:

```bash
test/ssh/ensure-key.sh     # prints the private key path
```

The key is **baked into the images**: for the `kitchen` user (passwordless
sudo) in the VM image, for root in the LXC template. Images built on another
machine (with another key) will not accept yours: rebuild them (§5) or share
the key.

To use a different key: `KITCHEN_SSH_KEY=/path/to/key` (kitchen and
`stand.sh`), `TF_VAR_ssh_public_key_file=/path/to/key.pub` (templates). The
images must then be built with it as well (the builders use `test/ssh/…`).

### 4.3. Gems

Two independent bundles: kitchen-terraform needs older test-kitchen and
InSpec.

```bash
# kitchen.yml (bootstrap*): test-kitchen 4, kitchen-proxmox, kitchen-salt
bundle install
bin/kitchen version                  # Test Kitchen version 4.x

# kitchen.terraform.yml (join*): test-kitchen 3.9, kitchen-terraform, InSpec 5
(cd test/terraform && bundle config set --local path vendor/bundle && bundle install)
BUNDLE_GEMFILE=test/terraform/Gemfile bundle exec kitchen version   # 3.9.1
```

`test/terraform/vendor/` and `test/terraform/.bundle/` are git-ignored.

### 4.4. containerd formula

```bash
git clone <salt-containerd-formula repo> ../salt-containerd-formula
# or: export CONTAINERD_FORMULA_PATH=/path/to/salt-containerd-formula
```

---

## 5. Building the images

Both builders run in Docker and write the result **next to themselves**. A
rerun overwrites the file; downloaded base images are cached in `.cache/`
next to it.

### 5.1. VM image (qcow2): `master-*`, `worker-*` and `bootstrap*`

```bash
SALT_VERSION=3008.5 test/proxmox/qcow/run.sh
# -> test/proxmox/qcow/debian-13-salt-3008-5.qcow2  (~600 MB, 2–4 min with KVM)
```

Contents: the official Debian 13 generic cloud image (SHA512 verified) +
`virt-customize`:

- qemu-guest-agent (kitchen and OpenTofu read the IP through it);
- Salt onedir (`salt-minion`, `salt-master`, `salt-ssh`) pinned to the
  version; the services are disabled, and a systemd preset keeps them off on
  the first boot (empty `/etc/machine-id` → `preset-all`);
- `unattended-upgrades` removed, `apt-daily*` masked (no dpkg lock races);
- user `kitchen` (sudo NOPASSWD) with the test key;
- consoles: VGA 1280×800 (`video=`) for noVNC and serial ttyS0 for xterm.js,
  both with root autologin and `journalctl -f` (Ctrl+C = shell, `exit` =
  back to the journal);
- 20G disk (cloud-init grows the root filesystem on boot).

Variables: `SALT_VERSION`, `NAME`, `DISK_SIZE` [20G], `CONSOLE_JOURNAL` [1].
`/dev/kvm` is passed through automatically when available.

### 5.2. LXC template (tar.zst): `lb-1`

```bash
SALT_VERSION=3008.5 test/proxmox/lxc/run.sh
# -> test/proxmox/lxc/debian-13-salt-lb-3008-5.tar.zst  (~160 MB, ~2 min)
```

Contents: the official `debian-13-standard` from the Proxmox catalog (SHA512
from the catalog) + a chroot: `salt-master`, `salt-ssh` (pinned), `haproxy`,
`openssh-server`, the test key for root, services disabled (+ preset),
`apt-daily*` masked.

The builder container runs with `--cap-add SYS_ADMIN` and
`apparmor=unconfined`: `/proc` is mounted in the chroot, without it the Salt
onedir Python cannot find its bundled libraries (`libtinfow.so.6`, `$ORIGIN`
rpath).

Variables: `SALT_VERSION` (required), `NAME`, `BASE_FILE` [latest amd64
`debian-13-standard` in the catalog].

---

## 6. Publishing the templates to Proxmox

`test/terraform/templates` uploads both files through the HTTP API (no SSH
to the node) and turns the qcow2 into a VM template.

```bash
test/terraform/templates/run.sh init
test/terraform/templates/run.sh apply
```

`run.sh` takes the credentials from `kitchen.local.yml` and the public key
from `test/ssh/kitchen_ed25519.pub` (or `KITCHEN_SSH_KEY.pub`), and runs
OpenTofu in the module directory. Result:

| What | Where |
|---|---|
| `local:import/debian-13-salt-3008-5.qcow2` | files datastore |
| `local:vztmpl/debian-13-salt-lb-3008-5.tar.zst` | files datastore |
| VM template `debian-13-salt-3008-5` | disk and cloud-init drive on `vm_datastore`; q35, host CPU, 2 vCPU, 2 GiB, guest agent, `vga: std` + `serial0`, cloud-init: `kitchen` + key, DHCP |

A rerun without changes does nothing. A rebuilt image (different checksum)
is uploaded again and the VM template is **recreated**
(`replace_triggered_by`); existing (full) clones are not affected.

Variables (`-var name=value` or `TF_VAR_name`):

| Variable | Default | |
|---|---|---|
| `salt_versions` | `["3008.5"]` | both files must be built for each |
| `lxc` | `true` | upload the LXC template too |
| `node_name` | first node by name | |
| `files_datastore` | `local` | `import` + `vztmpl` |
| `vm_datastore` | `local-lvm` | template disk |
| `template_prefix` | `debian-13-salt-` | = `PROXMOX_TEMPLATE_PREFIX` in kitchen |
| `vm_ids` | `{}` | fixed VMIDs, e.g. `{"3008.5"=9000}` |
| `pool`, `bridge`, `disk_size`, `ci_user` | — / `vmbr0` / 20 / `kitchen` | |
| `ssh_public_key_file` | `test/ssh/kitchen_ed25519.pub` | |

> **Important:** there must be no other VM in Proxmox with the template's
> name (`debian-13-salt-3008-5`). `test/terraform/join` expects exactly one
> VM with that name, and kitchen-proxmox looks it up by name too. Delete an
> old hand-made template before the first `apply`.

The module state is local (`test/terraform/templates/terraform.tfstate`,
git-ignored) and tied to one Proxmox. For a second cluster use a separate
workspace: `run.sh workspace new <pve>` before `apply`.

---

## 7. Running the tests

### 7.1. `bootstrap*` (single VM, `kitchen.yml`)

```bash
bin/kitchen list 'bootstrap.*-3008-5'
bin/kitchen test 'bootstrap.*-3008-5' -c 2      # both modes in parallel, ~6 and ~11 min
bin/kitchen test bootstrap-debian-13-3008-5     # just one
```

Cycle: clone the template → `kitchen-salt` applies `bootstrap` (haproxy,
prerequisites) → `post_converge` hooks run `test/kitchen/bootstrap/setup.sh`
and `run.sh` (bootstrap scenario) → InSpec `test/integration/bootstrap`
(4 controls) → `post_verify` checks `kubeadm.reset` (`reset.sh`) → destroy.

Running `bootstrap*` in parallel is safe.

### 7.2. `join*` (lb-1 + 3 VMs, `kitchen.terraform.yml`)

```bash
export BUNDLE_GEMFILE=test/terraform/Gemfile KITCHEN_YAML=kitchen.terraform.yml
bundle exec kitchen list 'join.*-3008-5'
bundle exec kitchen test join-debian-13-3008-5       # minion, ~8 min
bundle exec kitchen test join-ssh-debian-13-3008-5   # ssh,    ~13 min
```

> **One instance at a time, no `-c`.** All instances share the
> `test/terraform/join` directory, and OpenTofu keeps the selected workspace
> in the shared `.terraform/environment`: parallel instances switch each
> other's workspace (one instance's destroy then hits the other's state
> lock).

Cycle:

1. **create/converge**: OpenTofu, in workspace
   `kitchen-terraform-<instance>`, creates `lb-1` (LXC from the vztmpl:
   unprivileged, `nesting=1`, console mode `shell`) and full clones
   `master-1`, `worker-1`, `worker-2`; waits for the IPs (guest agent for
   VMs, interfaces for the CT).
2. **post_converge**: `test/kitchen/join/stand.sh <minion|ssh>` on the
   workstation:
   - reads the addresses from `tofu output` (`hosts`, `lb_host`);
   - waits for SSH (lb-1 as root, VMs as `kitchen`) and cloud-init on the
     VMs;
   - ships the payload (formula, containerd, `orch/`, pillar
     `test/salt/pillar/join_acceptance`, scripts) to `/srv/kitchen-stand`;
   - `setup.sh master` on lb-1: haproxy `*:7443 → master-1:6443`,
     salt-master under systemd (nodegroups, roster/key in ssh mode),
     `controlPlaneEndpoint: <lb-1 IP>:7443`;
   - `setup.sh node` on every VM: minion → lb-1 (or lb-1's key in
     `authorized_keys` in ssh mode), a `ps` sampler (catches tokens in argv);
   - `setup.sh connect` on lb-1: ping/sync;
   - `run.sh` on lb-1: bootstrap → dry run → failure on worker-2 (port 10250
     taken) → join in batches of 1 → rerun is a no-op, a registered target
     is refused → label removal through `kubeadm.node_meta`.
     `kubectl`/`kubeadm` run on master-1 through Salt.
3. **verify**: InSpec `test/integration/join`:

   | System | Host, user | Controls |
   |---|---|---|
   | `lb` | lb-1, root | `join-scenario` (scenario logs) |
   | `master` | master-1, kitchen + sudo | `join-tokens`, `join-nodes` |
   | `workers` | worker-1/2, kitchen + sudo | `join-worker-node` |
4. **destroy**: OpenTofu removes everything, the workspace is deleted.

The nodes stay `NotReady`: no CNI is installed on the stand, as expected.

### 7.3. Useful flags

```bash
... kitchen test <inst> --destroy=never     # keep the stand after the run
... kitchen test <inst> --destroy=passing   # (default) destroy only on success
... kitchen converge <inst> / verify <inst> / destroy <inst>
KITCHEN_BOOTSTRAP_RESET=0 bin/kitchen verify bootstrap-...   # skip the reset after verify
--log-level=info                            # verbose output
```

A repeated `converge` of the same stand skips the scenario once it has
passed (`/tmp/kubeadm-acceptance/joined` on lb-1, `…/bootstrapped` on the
bootstrap VM). To run it again, `destroy` first.

---

## 8. Manual stand and debugging

### 8.1. A stand without kitchen

Handy for debugging the scripts: a separate workspace, the scenario through
`STAND_WORKSPACE`.

```bash
eval "$(ruby -ryaml -rshellwords -e 'd=YAML.load_file("kitchen.local.yml")["driver"];
  puts "export PROXMOX_VE_ENDPOINT=#{d["proxmox_url"].shellescape}";
  puts "export PROXMOX_VE_API_TOKEN=#{"#{d["proxmox_token_id"]}=#{d["proxmox_token_secret"]}".shellescape}"')"
TF=test/terraform/bin/terraform; M=test/terraform/join; K=test/ssh/kitchen_ed25519
VARS=(-var template_name=debian-13-salt-3008-5
      -var lb_template=local:vztmpl/debian-13-salt-lb-3008-5.tar.zst
      -var "lb_ssh_public_key=$(cat $K.pub)"
      -var name_prefix=kitchen-kubeadm-smoke-)

$TF -chdir=$M workspace new smoke
$TF -chdir=$M apply "${VARS[@]}"
# only lb-1 and master-1:
#   $TF -chdir=$M apply "${VARS[@]}" -target=proxmox_virtual_environment_container.lb \
#        -target='proxmox_virtual_environment_vm.node["master-1"]'
$TF -chdir=$M output

STAND_WORKSPACE=smoke test/kitchen/join/stand.sh minion    # or ssh

# recreate the machines (e.g. after a new template) for a clean run:
$TF -chdir=$M apply "${VARS[@]}" -replace=proxmox_virtual_environment_container.lb \
  -replace='proxmox_virtual_environment_vm.node["master-1"]'   # and so on

# clean up
$TF -chdir=$M destroy "${VARS[@]}"
$TF -chdir=$M workspace select default && $TF -chdir=$M workspace delete smoke
```

Do not run a manual stand at the same time as kitchen `join*` (same module
directory).

### 8.2. Logging in

```bash
ssh -i test/ssh/kitchen_ed25519 root@<lb-1 IP>      # LXC: root, no sudo
ssh -i test/ssh/kitchen_ed25519 kitchen@<VM IP>     # VM: kitchen + sudo
bin/kitchen login bootstrap-debian-13-3008-5
```

The LXC template has no `sftp-server`, so plain `scp` does not work; use
`scp -O` or `ssh root@lb 'cat > file' < file`.

### 8.3. Where the logs are

| What | Where |
|---|---|
| `join` scenario logs (bootstrap/test-mode/failure/join/rerun/…), `joined` marker | lb-1: `/tmp/kubeadm-acceptance/` |
| salt-master | lb-1: `journalctl -u salt-master -f` (level `info`) |
| haproxy | lb-1: `journalctl -u haproxy` |
| `ps` samples (tokens/kubeadm in argv) | every VM: `/tmp/kubeadm-acceptance/ps-*.log` |
| `bootstrap` scenario | VM: `/tmp/kubeadm-acceptance/` |
| kitchen | `.kitchen/logs/`, output with `--log-level=info` |

### 8.4. Proxmox consoles

- **noVNC**: the VGA screen, tty1 (1280×800);
- **xterm.js**: serial0/ttyS0, text can be copied;
- both autologin as root and run `journalctl -f`; Ctrl+C = shell,
  `exit`/Ctrl+D = back to the journal;
- xterm.js only shows output produced after it connects: if the system is
  quiet, the screen stays empty, which is normal;
- lb-1 (LXC): console mode `shell`, a root shell right away.

---

## 9. Updating images, new Salt version

After changing the builders, the image contents or the key:

```bash
SALT_VERSION=3008.5 test/proxmox/qcow/run.sh
SALT_VERSION=3008.5 test/proxmox/lxc/run.sh
test/terraform/templates/run.sh apply          # re-uploads and recreates the template
```

A new Salt version (e.g. `3008.6`):

1. build both images with `SALT_VERSION=3008.6`;
2. `test/terraform/templates/run.sh apply -var 'salt_versions=["3008.5","3008.6"]'`
   (or change the default in `variables.tf`);
3. add the platform to `kitchen.yml` and `kitchen.terraform.yml`
   (`salt_versions` in the ERB: `'3008-6' => '3008.6'`).

---

## 10. Limitations and known pitfalls

- **`join*` strictly one at a time** (§7.2).
- **Salt 3006.30** is not supported by the stand: the `*-3006-30` platforms
  are still in the configs, but there are no images/templates for them, so
  those instances fail on the template lookup. Filter the instances
  (`'join.*-3008-5'`).
- **The template name must be unique** in Proxmox (§6).
- **The guest network must be reachable** from the workstation (§2).
- **MTU:** if the bridge runs over a tunnel (MTU < 1500), the guests need
  the same MTU, otherwise apt/kubeadm stall on large packets. The `join`
  module does not set the MTU yet.
- **Token permissions:** without `Datastore.AllocateTemplate` the template
  upload fails with `use of closed network connection` (really a 403).
- **No sftp-server in the LXC template** (§8.2).
- `unclosed Runner … call destroy()` warnings in the salt-run output are Salt
  3008 noise, not errors. `ERROR: Minions returned with non-zero exit code`
  in the `run.sh` output comes from the expected negative checks.

---

## 11. File map

| Path | What |
|---|---|
| `kitchen.yml` | `bootstrap*` (and `default`) on kitchen-proxmox |
| `kitchen.terraform.yml` | `join*` on kitchen-terraform |
| `kitchen.local.yml` | Proxmox credentials (not in git) |
| `test/ssh/ensure-key.sh` | test SSH key |
| `test/proxmox/qcow/` | VM image builder (`Dockerfile`, `run.sh`) |
| `test/proxmox/lxc/` | lb-1 LXC template builder |
| `test/terraform/bin/terraform` | wrapper: OpenTofu, with the version string kitchen-terraform expects |
| `test/terraform/templates/` | image upload and VM template |
| `test/terraform/join/` | `join` stand: lb-1 + 3 VMs |
| `test/terraform/Gemfile` | gems for `kitchen.terraform.yml` |
| `test/kitchen/bootstrap/` | `bootstrap` scenario hooks |
| `test/kitchen/join/` | `stand.sh` (workstation), `setup.sh`, `run.sh`, `port-blocker.py` (machines) |
| `test/salt/pillar/bootstrap_acceptance/`, `join_acceptance/` | scenario pillars |
| `test/integration/bootstrap/`, `join/` | InSpec |
