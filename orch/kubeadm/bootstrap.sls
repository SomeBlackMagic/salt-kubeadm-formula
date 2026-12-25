{#- Create the first control-plane node. #}
{%- set transport = salt['pillar.get'](
      'kubeadm:orchestrate:transport', 'minion'
    ) %}
{%- set masters_nodegroup = salt['pillar.get'](
      'kubeadm:orchestrate:nodegroups:masters', ''
    ) %}
{%- set source_ip = salt['pillar.get'](
      'kubeadm:orchestrate:source_ip', None
    ) %}
{%- set endpoint = salt['pillar.get'](
      'kubeadm:cluster:controlPlaneEndpoint', ''
    ) %}
{%- set ignore_preflight_errors = salt['pillar.get'](
      'kubeadm:_ignore_preflight_errors', []
    ) %}
{%- set init_node = salt['saltutil.runner'](
      'kubeadm.pick_init_node',
      nodegroup=masters_nodegroup,
      source_ip=source_ip,
      transport=transport
    ) %}
{%- set cluster_exists = salt['saltutil.runner'](
      'kubeadm.cluster_exists',
      nodegroup=masters_nodegroup,
      transport=transport
    ) %}
{%- set skip_phases = [] %}
{%- if salt['pillar.get'](
      'kubeadm:addons:kube_proxy:managed_by', 'kubeadm'
    ) == 'external' %}
  {%- do skip_phases.append('addon/kube-proxy') %}
{%- endif %}
{%- if salt['pillar.get'](
      'kubeadm:addons:coredns:managed_by', 'kubeadm'
    ) == 'external' %}
  {%- do skip_phases.append('addon/coredns') %}
{%- endif %}

{#- Fail-closed: anything but an explicit `false` refuses the bootstrap.
    A runner exception comes back from saltutil.runner as a string. #}
bootstrap_guard:
{%- if cluster_exists is sameas false %}
  test.succeed_without_changes:
    - name: Kubernetes cluster does not exist
{%- elif cluster_exists is sameas true %}
  test.fail_without_changes:
    - name: Kubernetes cluster exists; bootstrap refused, use join-controlplane
{%- else %}
  test.fail_without_changes:
    - name: {{ ('Unable to verify the Kubernetes cluster state; '
                ~ 'bootstrap refused: ' ~ cluster_exists) | tojson }}
{%- endif %}

{#- kubeadm_orch states run under test=True too (salt.runner does not);
    they are master-side: `salt-run saltutil.sync_states` is required. #}
endpoint_precheck:
  kubeadm_orch.endpoint_reachable:
    - endpoint: {{ endpoint | tojson }}
    - require:
      - test: bootstrap_guard

bootstrap_start:
  kubeadm_orch.event:
    - tag: kubeadm/bootstrap/start/{{ init_node }}
    - require:
      - kubeadm_orch: endpoint_precheck

containerd_on_init:
  salt.state:
    - tgt: {{ init_node | tojson }}
    - sls: containerd
    - test: {{ opts['test'] | tojson }}
{%- if transport == 'ssh' %}
    - ssh: True
{%- endif %}
    - require:
      - kubeadm_orch: endpoint_precheck

node_states_init:
  salt.state:
    - tgt: {{ init_node | tojson }}
    - sls: kubeadm
    - test: {{ opts['test'] | tojson }}
{%- if transport == 'ssh' %}
    - ssh: True
{%- endif %}
    - require:
      - salt: containerd_on_init

bootstrap_node_states:
  kubeadm_orch.event:
    - tag: kubeadm/bootstrap/node-states/{{ init_node }}
    - require:
      - salt: node_states_init

preflight:
  salt.state:
    - tgt: {{ init_node | tojson }}
    - sls: kubeadm.init_cluster
    - pillar:
        kubeadm:
          _phase: preflight
          _ignore_preflight_errors: {{ ignore_preflight_errors | tojson }}
    - test: {{ opts['test'] | tojson }}
{%- if transport == 'ssh' %}
    - ssh: True
{%- endif %}
    - require:
      - salt: node_states_init

bootstrap_preflight:
  kubeadm_orch.event:
    - tag: kubeadm/bootstrap/preflight/{{ init_node }}
    - require:
      - salt: preflight

init_cluster:
  salt.state:
    - tgt: {{ init_node | tojson }}
    - sls: kubeadm.init_cluster
    - pillar:
        kubeadm:
          _phase: init
          _skip_phases: {{ skip_phases | tojson }}
          _init_dry_run: {{ salt['pillar.get'](
                'kubeadm:orchestrate:init_dry_run', False
              ) | tojson }}
          _ignore_preflight_errors: {{ ignore_preflight_errors | tojson }}
    - test: {{ opts['test'] | tojson }}
{%- if transport == 'ssh' %}
    - ssh: True
{%- endif %}
    - require:
      - salt: preflight

bootstrap_init:
  kubeadm_orch.event:
    - tag: kubeadm/bootstrap/init/{{ init_node }}
    - require:
      - salt: init_cluster

init_health:
  salt.state:
    - tgt: {{ init_node | tojson }}
    - sls: kubeadm.init_cluster
    - pillar:
        kubeadm:
          _phase: health
    - test: {{ opts['test'] | tojson }}
{%- if transport == 'ssh' %}
    - ssh: True
{%- endif %}
    - require:
      - salt: init_cluster

bootstrap_healthy:
  kubeadm_orch.event:
    - tag: kubeadm/bootstrap/healthy/{{ init_node }}
    - require:
      - salt: init_health

bootstrap_done:
  kubeadm_orch.event:
    - tag: kubeadm/bootstrap/done/{{ init_node }}
    - require:
      - salt: init_health

{#- onfail treats test-mode `None` results as met: no failure event on dry runs. #}
{%- if not opts['test'] %}

bootstrap_failed:
  kubeadm_orch.event:
    - tag: kubeadm/bootstrap/failed/{{ init_node }}
    - onfail:
      - kubeadm_orch: endpoint_precheck
      - salt: containerd_on_init
      - salt: node_states_init
      - salt: preflight
      - salt: init_cluster
      - salt: init_health
{%- endif %}
