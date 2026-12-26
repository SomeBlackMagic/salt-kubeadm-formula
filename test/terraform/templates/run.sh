#!/usr/bin/env bash
# Terraform wrapper for test/terraform/templates: fills the provider
# credentials from kitchen.local.yml (as kitchen.terraform.yml does) and the
# SSH key from KITCHEN_SSH_KEY, then runs the client in this directory.
#
#   test/terraform/templates/run.sh init
#   test/terraform/templates/run.sh apply
#   test/terraform/templates/run.sh apply -var 'salt_versions=["3008.5","3006.30"]'
#
# Already exported PROXMOX_VE_* / TF_VAR_* variables win.
set -euo pipefail

here="$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
repo="$(cd "${here}/../../.." && pwd)"

if [[ -z "${PROXMOX_VE_ENDPOINT:-}" || -z "${PROXMOX_VE_API_TOKEN:-}" ]] \
  && [[ -f "${repo}/kitchen.local.yml" ]]; then
  # Prints shell assignments; values are quoted by Ruby's shellescape.
  eval "$(ruby -ryaml -rshellwords -e '
    d = (YAML.load_file(ARGV[0]) || {})["driver"] || {}
    url, id, secret = d.values_at("proxmox_url", "proxmox_token_id", "proxmox_token_secret")
    puts "export PROXMOX_VE_ENDPOINT=#{url.to_s.shellescape}" if url && ENV["PROXMOX_VE_ENDPOINT"].to_s.empty?
    puts "export PROXMOX_VE_API_TOKEN=#{"#{id}=#{secret}".shellescape}" if id && secret && ENV["PROXMOX_VE_API_TOKEN"].to_s.empty?
    puts "export PROXMOX_VE_INSECURE=true" if d["ssl_verify"].to_s == "false" && ENV["PROXMOX_VE_INSECURE"].to_s.empty?
  ' "${repo}/kitchen.local.yml")"
fi

if [[ -z "${TF_VAR_ssh_public_key_file:-}" && -n "${KITCHEN_SSH_KEY:-}" ]]; then
  export TF_VAR_ssh_public_key_file="${KITCHEN_SSH_KEY}.pub"
fi

exec "${repo}/test/terraform/bin/terraform" -chdir="${here}" "$@"