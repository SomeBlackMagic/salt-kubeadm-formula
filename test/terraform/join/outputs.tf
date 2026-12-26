# Read by test/kitchen/join/stand.sh (hosts) and by the kitchen-terraform
# verifier (master_hosts, worker_hosts: InSpec needs lists of addresses).

output "hosts" {
  description = "Minion ID => IPv4 address."
  value       = local.hosts

  precondition {
    condition     = alltrue([for ip in values(local.hosts) : ip != null])
    error_message = "qemu-guest-agent reported no IPv4 address for some VMs."
  }
}

output "master_hosts" {
  value = [local.hosts[var.nodes[0]]]
}

output "worker_hosts" {
  # Nodes outside a -target'ed apply are skipped instead of failing.
  value = [for name in slice(var.nodes, 1, length(var.nodes)) : local.hosts[name] if contains(keys(local.hosts), name)]
}

output "lb_host" {
  description = "IPv4 address of lb-1 (salt-master + haproxy); SSH as root."
  value       = local.lb_host

  precondition {
    condition     = local.lb_host != null
    error_message = "lb-1 reported no IPv4 address."
  }
}

output "lb_hosts" {
  description = "lb_host as a list (kitchen-terraform verifier hosts_output)."
  value       = [local.lb_host]
}
