variable "template_name" {
  description = "Name of the Proxmox VM template to clone (one per Salt version)."
  type        = string
}

variable "nodes" {
  description = "Salt minion IDs of the stand; the first one is the master."
  type        = list(string)
  default     = ["master-1", "worker-1", "worker-2"]

  validation {
    condition     = length(var.nodes) >= 2 && startswith(var.nodes[0], "master-")
    error_message = "The first node must be a master-* and at least one worker must follow."
  }
}

variable "name_prefix" {
  description = "VM name prefix; empty = derived from the kitchen-terraform workspace (one per instance)."
  type        = string
  default     = ""
}

variable "target_node" {
  description = "Proxmox node for the VMs; empty = the template's node."
  type        = string
  default     = ""
}

variable "pool" {
  description = "Proxmox resource pool; empty = none."
  type        = string
  default     = ""
}

variable "datastore" {
  description = "Datastore for the cloned disks; empty = the template's."
  type        = string
  default     = ""
}

variable "bridge" {
  description = "Network bridge of the VM NIC."
  type        = string
  default     = "vmbr0"
}

variable "cpus" {
  type    = number
  default = 2
}

variable "cpu_type" {
  type    = string
  default = "x86-64-v2-AES"
}

variable "memory" {
  description = "Memory per VM, MiB."
  type        = number
  default     = 4096
}

# --- lb-1 (LXC) ------------------------------------------------------------------

variable "lb_template" {
  description = "Volume id of the lb-1 LXC template, e.g. local:vztmpl/debian-13-salt-lb-3008-5.tar.zst (test/terraform/templates)."
  type        = string
}

variable "lb_ssh_public_key" {
  description = "SSH public key for root on lb-1 (the private half is KITCHEN_SSH_KEY)."
  type        = string
}

variable "lb_datastore" {
  description = "Datastore for the lb-1 root disk; empty = datastore, else local-lvm."
  type        = string
  default     = ""
}

variable "lb_cpus" {
  type    = number
  default = 1
}

variable "lb_memory" {
  description = "lb-1 memory, MiB."
  type        = number
  default     = 1024
}

variable "lb_disk_size" {
  description = "lb-1 root disk, GB."
  type        = number
  default     = 8
}
