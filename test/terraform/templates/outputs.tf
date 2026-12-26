output "vm_templates" {
  description = "Salt version => VM template name and VMID."
  value = {
    for v, vm in proxmox_virtual_environment_vm.template :
    v => { name = vm.name, vm_id = vm.vm_id, node = vm.node_name }
  }
}

output "lxc_templates" {
  description = "Salt version => volume id of the LXC template (pct create <id> <volid>)."
  value       = { for v, f in proxmox_virtual_environment_file.lxc : v => f.id }
}