{#- Join this node to an existing cluster; applied only by
    orch.kubeadm.join-* (see the `kubeadm.join_node` runner), which passes
    a fresh bootstrap token and CA hashes through the `kubeadm:_join` step
    pillar. The token is never written to a pillar file or left on disk. #}
{%- from 'kubeadm/map.jinja' import kubeadm with context %}
{%- set join = salt['pillar.get']('kubeadm:_join', {}) %}
{%- set ignore_preflight_errors = salt['pillar.get'](
      'kubeadm:_ignore_preflight_errors', []
    ) %}

{%- if not join.get('token') %}
kubeadm_join_refused:
  test.fail_without_changes:
    - comment: >-
        kubeadm.join needs runtime join data (kubeadm:_join); run it through
        orch.kubeadm.join-worker
{%- else %}
  {%- set rendered_join_config %}
    {%- include 'kubeadm/files/join.yaml.jinja' %}
  {%- endset %}

kubeadm_join:
  kubeadm.joined:
    - config: {{ kubeadm.paths.config_dir }}/join.yaml
    - ignore_preflight_errors: {{ ignore_preflight_errors | tojson }}
    - config_contents: |
        {{ rendered_join_config | trim | indent(8) }}

kubeadm_join_postcheck:
  kubeadm.healthy:
    - checks:
      - kubelet
      - kubelet_conf
    - retries: {{ kubeadm.orchestrate.health.retries }}
    - interval: {{ kubeadm.orchestrate.health.interval }}
    - require:
      - kubeadm: kubeadm_join
{%- endif %}
