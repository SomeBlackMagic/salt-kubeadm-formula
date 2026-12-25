{#- Install host tools required by kubeadm preflight, kubelet and kube-proxy
    (conntrack, iptables, socat, ...). #}
{%- from 'kubeadm/map.jinja' import kubeadm with context %}
{%- set prerequisites = kubeadm.prerequisites %}
{%- set pkgs = prerequisites.pkgs
      or prerequisites.pkgs_by_os_family.get(grains.get('os_family'), []) %}

{%- if prerequisites.install and pkgs %}
kubeadm_prerequisites:
  pkg.installed:
    - pkgs: {{ pkgs | tojson }}
{%- endif %}