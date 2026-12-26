variable "salt_versions" {
  description = "Salt versions to publish; the images must be built for each (test/proxmox/{qcow,lxc}/run.sh)."
  type        = list(string)
  default     = ["3008.5"]

  validation {
    condition     = alltrue([for v in var.salt_versions : can(regex("^[0-9]{4}\\.[0-9]+$", v))])
    error_message = "Salt versions must look like 3008.5 or 3006.30."
  }
}

variable "lxc" {
  description = "Also upload the LXC template (debian-13-salt-lb-<ver>.tar.zst)."
  type        = bool
  default     = true
}

variable "node_name" {
  description = "Proxmox node for the uploads and the templates; empty = first node by name."
  type        = string
  default     = ""
}

variable "files_datastore" {
  description = "Datastore for the uploaded files; needs the import and vztmpl content types."
  type        = string
  default     = "local"
}

variable "vm_datastore" {
  description = "Datastore for the template disk and cloud-init drive."
  type        = string
  default     = "local-lvm"
}

variable "template_prefix" {
  description = "VM template name prefix; must match PROXMOX_TEMPLATE_PREFIX of the kitchen configs."
  type        = string
  default     = "debian-13-salt-"
}

variable "vm_ids" {
  description = "Fixed VMIDs per Salt version, e.g. { \"3008.5\" = 9000 }; missing = next free id."
  type        = map(number)
  default     = {}
}

variable "pool" {
  description = "Proxmox resource pool for the templates; empty = none."
  type        = string
  default     = ""
}

variable "bridge" {
  description = "Network bridge of the template NIC."
  type        = string
  default     = "vmbr0"
}

variable "disk_size" {
  description = "Template disk size, GB (not smaller than the image's virtual size)."
  type        = number
  default     = 20
}

variable "ci_user" {
  description = "cloud-init user; must match the kitchen transport username."
  type        = string
  default     = "kitchen"
}

variable "ssh_public_key_file" {
  description = "Public key file(s) for the cloud-init user (one key per line); empty = test/ssh/kitchen_ed25519.pub."
  type        = string
  default     = ""
}

variable "upload_timeout" {
  description = "Upload timeout per file, seconds."
  type        = number
  default     = 1800
}