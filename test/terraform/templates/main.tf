# Uploads the images built by test/proxmox/{qcow,lxc}/run.sh to Proxmox and
# turns the qcow2 into the VM template that kitchen.yml and
# kitchen.terraform.yml clone (one per Salt version):
#
#   test/proxmox/qcow/debian-13-salt-<ver>.qcow2
#     -> <files_datastore>:import/debian-13-salt-<ver>.qcow2
#     -> VM template "debian-13-salt-<ver>" (disk and cloud-init drive on
#        vm_datastore)
#   test/proxmox/lxc/debian-13-salt-lb-<ver>.tar.zst
#     -> <files_datastore>:vztmpl/debian-13-salt-lb-<ver>.tar.zst
#
# Both uploads go through the HTTP API (no SSH to the node). The files
# datastore must allow the "import" and "vztmpl" content types.
#
# A rebuilt image (changed checksum) re-uploads the file and recreates the
# template. Keep the built files around: the plan reads them.
#
# Credentials come from the environment only:
#   PROXMOX_VE_ENDPOINT, PROXMOX_VE_API_TOKEN, PROXMOX_VE_INSECURE
# ./run.sh fills them from kitchen.local.yml.

terraform {
  required_version = ">= 1.6.0"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.127"
    }
  }
}

provider "proxmox" {}

data "proxmox_virtual_environment_nodes" "all" {}

locals {
  images_dir   = abspath("${path.module}/../../proxmox")
  node_name    = var.node_name != "" ? var.node_name : sort(data.proxmox_virtual_environment_nodes.all.names)[0]
  ssh_key_file = var.ssh_public_key_file != "" ? pathexpand(var.ssh_public_key_file) : abspath("${path.module}/../../ssh/kitchen_ed25519.pub")
  ssh_keys     = [for line in split("\n", trimspace(file(local.ssh_key_file))) : trimspace(line) if trimspace(line) != ""]

  # "3008.5" => "3008-5"
  versions = { for v in var.salt_versions : v => replace(v, ".", "-") }
}

# --- uploads -----------------------------------------------------------------

resource "proxmox_virtual_environment_file" "qcow" {
  for_each = local.versions

  node_name      = local.node_name
  datastore_id   = var.files_datastore
  content_type   = "import"
  overwrite      = true
  timeout_upload = var.upload_timeout

  source_file {
    path = "${local.images_dir}/qcow/debian-13-salt-${each.value}.qcow2"
  }
}

resource "proxmox_virtual_environment_file" "lxc" {
  for_each = var.lxc ? local.versions : {}

  node_name      = local.node_name
  datastore_id   = var.files_datastore
  content_type   = "vztmpl"
  overwrite      = true
  timeout_upload = var.upload_timeout

  source_file {
    path = "${local.images_dir}/lxc/debian-13-salt-lb-${each.value}.tar.zst"
  }
}

# --- VM templates --------------------------------------------------------------

resource "proxmox_virtual_environment_vm" "template" {
  for_each = local.versions

  # Must match template_name in kitchen.yml / kitchen.terraform.yml.
  name        = "${var.template_prefix}${each.value}"
  description = "test-kitchen template for salt-kubeadm-formula, Salt ${each.key} (managed by test/terraform/templates)"
  tags        = ["kitchen", "salt-kubeadm-formula", "template"]
  node_name   = local.node_name
  vm_id       = lookup(var.vm_ids, each.key, null)
  pool_id     = var.pool != "" ? var.pool : null

  template        = true
  started         = false
  on_boot         = false
  stop_on_destroy = true

  machine       = "q35"
  scsi_hardware = "virtio-scsi-single"
  boot_order    = ["scsi0"]

  operating_system {
    type = "l26"
  }

  cpu {
    cores = 2
    type  = "host"
  }

  memory {
    dedicated = 2048
  }

  agent {
    enabled = true
    trim    = true
  }

  disk {
    interface    = "scsi0"
    datastore_id = var.vm_datastore
    import_from  = proxmox_virtual_environment_file.qcow[each.key].id
    size         = var.disk_size
    discard      = "on"
    ssd          = true
    iothread     = true
  }

  network_device {
    bridge = var.bridge
  }

  serial_device {}

  # Separate consoles: noVNC = VGA (tty1), xterm.js = serial0 (ttyS0). With
  # vga=serial0 both share the serial socket, which QEMU gives to one client.
  vga {
    type = "std"
  }

  initialization {
    datastore_id = var.vm_datastore
    interface    = "ide2"

    ip_config {
      ipv4 {
        address = "dhcp"
      }
    }

    user_account {
      username = var.ci_user
      keys     = local.ssh_keys
    }
  }

  lifecycle {
    # import_from only applies on creation: a new image needs a new template.
    replace_triggered_by = [proxmox_virtual_environment_file.qcow[each.key]]
  }
}