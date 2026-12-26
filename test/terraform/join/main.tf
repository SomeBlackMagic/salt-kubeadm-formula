# Multi-node stand for the worker join acceptance (kitchen.terraform.yml):
# one VM per entry of `nodes`, full clones of the Salt template that
# kitchen.yml uses. Template requirements are the same as there (cloud-init
# drive with the SSH user and key, qemu-guest-agent for the IP).
#
# Credentials come from the environment only (never variables, which
# kitchen-terraform puts on the command line):
#   PROXMOX_VE_ENDPOINT, PROXMOX_VE_API_TOKEN, PROXMOX_VE_INSECURE
# kitchen.terraform.yml fills them from kitchen.local.yml.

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

data "proxmox_virtual_environment_vms" "template" {
  filter {
    name   = "name"
    values = [var.template_name]
  }
}

locals {
  # kitchen-terraform-<instance> -> kitchen-kubeadm-<instance>-
  name_prefix = var.name_prefix != "" ? var.name_prefix : "${replace(terraform.workspace, "kitchen-terraform-", "kitchen-kubeadm-")}-"
  templates   = data.proxmox_virtual_environment_vms.template.vms
  template    = length(local.templates) == 1 ? local.templates[0] : null
  node_name   = var.target_node != "" ? var.target_node : try(local.template.node_name, "")
}

resource "proxmox_virtual_environment_vm" "node" {
  for_each = toset(var.nodes)

  # cloud-init on the template sets the hostname from the VM name.
  name            = "${local.name_prefix}${each.key}"
  description     = "salt-kubeadm-formula kitchen stand (${each.key}); safe to delete"
  tags            = ["kitchen", "salt-kubeadm-formula"]
  node_name       = local.node_name
  pool_id         = var.pool != "" ? var.pool : null
  started         = true
  on_boot         = false
  stop_on_destroy = true

  clone {
    vm_id        = local.template.vm_id
    node_name    = local.template.node_name
    datastore_id = var.datastore != "" ? var.datastore : null
    full         = true
    retries      = 3
  }

  agent {
    enabled = true
    timeout = "10m"

    wait_for_ip {
      ipv4 = true
    }
  }

  # Cloud-init drive, user and SSH key are inherited from the template.
  purge_on_destroy = true

  # kubeadm preflight requires >= 2 CPUs and >= 1700 MiB RAM.
  cpu {
    cores = var.cpus
    type  = var.cpu_type
  }

  memory {
    dedicated = var.memory
  }

  network_device {
    bridge = var.bridge
  }

  lifecycle {
    precondition {
      condition     = local.template != null
      error_message = "Expected exactly one VM named ${var.template_name}, found ${length(local.templates)}."
    }
  }
}

# lb-1: salt-master + haproxy (apiserver endpoint) in an LXC container from
# the vztmpl published by test/terraform/templates. No cloud-init in
# containers: Proxmox puts the SSH key into root's authorized_keys, so the
# stand scripts log in as root here.
resource "proxmox_virtual_environment_container" "lb" {
  description   = "salt-kubeadm-formula kitchen stand (lb-1: salt-master + haproxy); safe to delete"
  tags          = ["kitchen", "salt-kubeadm-formula"]
  node_name     = local.node_name
  pool_id       = var.pool != "" ? var.pool : null
  unprivileged  = true
  started       = true
  start_on_boot = false

  operating_system {
    template_file_id = var.lb_template
    type             = "debian"
  }

  initialization {
    hostname = "${local.name_prefix}lb-1"

    ip_config {
      ipv4 {
        address = "dhcp"
      }
    }

    user_account {
      keys = [trimspace(var.lb_ssh_public_key)]
    }
  }

  # systemd in Debian 13 needs nesting in an unprivileged container.
  features {
    nesting = true
  }

  # Proxmox console opens a root shell directly (cmode=shell), no getty/login.
  console {
    type = "shell"
  }

  cpu {
    cores = var.lb_cpus
  }

  memory {
    dedicated = var.lb_memory
    swap      = 0
  }

  disk {
    datastore_id = var.lb_datastore != "" ? var.lb_datastore : (var.datastore != "" ? var.datastore : "local-lvm")
    size         = var.lb_disk_size
  }

  network_interface {
    name   = "eth0"
    bridge = var.bridge
  }

  wait_for_ip {
    ipv4    = true
    timeout = "5m"
  }

  lifecycle {
    precondition {
      condition     = local.template != null
      error_message = "Expected exactly one VM named ${var.template_name}, found ${length(local.templates)}."
    }
  }
}

locals {
  # ipv4: interface => address ("eth0" => "192.0.2.10", may carry a /prefix)
  lb_host = try(
    split("/", proxmox_virtual_environment_container.lb.ipv4["eth0"])[0],
    null,
  )

  hosts = {
    for name, vm in proxmox_virtual_environment_vm.node :
    name => try(
      [for ip in flatten(vm.ipv4_addresses) : ip if !startswith(ip, "127.")][0],
      null,
    )
  }
}
