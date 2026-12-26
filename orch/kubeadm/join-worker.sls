{#- Join worker nodes in batches.

    salt-run state.orchestrate orch.kubeadm.join-worker \
      pillar='{"kubeadm": {"orchestrate": {"join_worker": {"targets": ["worker-1"]} } } }'

    Batches are rendered inline (no nested orchestrate: those are skipped
    under test=True). Join, postcheck, labels and cleanup are master-side
    kubeadm_orch states, so a dry run shows the real plan; a fresh bootstrap
    token is issued per batch when the join step runs, never at render. #}
{%- set transport = salt['pillar.get'](
      'kubeadm:orchestrate:transport', 'minion'
    ) %}
{%- set options = salt['pillar.get']('kubeadm:orchestrate:join_worker', {}) %}
{%- set batch_size = [options.get('batch_size', 5) | int, 1] | max %}
{%- set fail_fast = options.get('fail_fast', True) %}
{%- set max_fail = options.get('max_fail', 0) | int %}
{%- set keep_failed = options.get('keep_failed', False) %}
{%- set wait_ready = options.get('wait_ready', False) %}
{%- set replace = options.get('replace', False) %}
{%- set ignore_preflight_errors = salt['pillar.get'](
      'kubeadm:_ignore_preflight_errors', []
    ) %}
{%- set health = salt['pillar.get']('kubeadm:orchestrate:health', {}) %}
{%- set plan = salt['saltutil.runner'](
      'kubeadm.join_plan',
      masters=salt['pillar.get']('kubeadm:orchestrate:nodegroups:masters', ''),
      workers=salt['pillar.get']('kubeadm:orchestrate:nodegroups:workers', ''),
      transport=transport,
      source_ip=salt['pillar.get']('kubeadm:orchestrate:source_ip', None),
      targets=options.get('targets', []),
      decommissioned=salt['pillar.get'](
        'kubeadm:orchestrate:decommissioned', []
      )
    ) %}

{#- A runner exception comes back from saltutil.runner as a string. #}
join_worker_guard:
{%- if plan is mapping %}
  test.succeed_without_changes:
    - name: {{ ('Join source ' ~ plan.source ~ ', targets: '
                ~ (plan.targets | join(', ') or 'none')) | tojson }}
{%- else %}
  test.fail_without_changes:
    - name: {{ ('Unable to plan the worker join: ' ~ plan) | tojson }}
{%- endif %}

{%- if plan is mapping and not plan.targets %}

join_worker_nothing:
  test.succeed_without_changes:
    - name: No worker nodes to join
    - require:
      - test: join_worker_guard

{%- elif plan is mapping %}
  {%- set source = plan.source %}

join_worker_precheck:
  kubeadm_orch.join_precheck:
    - source: {{ source | tojson }}
    - targets: {{ plan.targets | tojson }}
    - transport: {{ transport | tojson }}
    - replace: {{ replace | tojson }}
    - require:
      - test: join_worker_guard

  {%- set previous = [] %}
  {%- for batch in plan.targets | batch(batch_size) %}
    {%- set n = loop.index %}
    {%- set tag = 'batch-' ~ n %}

    {%- if n > 1 and not fail_fast %}

join_worker_budget_{{ n }}:
  kubeadm_orch.failure_budget:
    - source: {{ source | tojson }}
    - targets: {{ previous | tojson }}
    - transport: {{ transport | tojson }}
    - max_fail: {{ max_fail }}
    - require:
      - kubeadm_orch: join_worker_precheck
    {%- endif %}

join_worker_start_{{ n }}:
  kubeadm_orch.event:
    - tag: kubeadm/join-worker/start/{{ tag }}
    - data:
        nodes: {{ batch | tojson }}
    - require:
      - kubeadm_orch: join_worker_precheck
    {%- if n > 1 and fail_fast %}
      - kubeadm_orch: join_worker_done_{{ n - 1 }}
    {%- elif n > 1 %}
      - kubeadm_orch: join_worker_budget_{{ n }}
    {%- endif %}

join_worker_containerd_{{ n }}:
  salt.state:
    - tgt: {{ batch | tojson }}
    - tgt_type: list
    - sls: containerd
    - test: {{ opts['test'] | tojson }}
    {%- if transport == 'ssh' %}
    - ssh: True
    {%- endif %}
    - require:
      - kubeadm_orch: join_worker_start_{{ n }}

join_worker_node_states_{{ n }}:
  salt.state:
    - tgt: {{ batch | tojson }}
    - tgt_type: list
    - sls: kubeadm
    - test: {{ opts['test'] | tojson }}
    {%- if transport == 'ssh' %}
    - ssh: True
    {%- endif %}
    - require:
      - salt: join_worker_containerd_{{ n }}

join_worker_join_{{ n }}:
  kubeadm_orch.nodes_joined:
    - source: {{ source | tojson }}
    - targets: {{ batch | tojson }}
    - transport: {{ transport | tojson }}
    - ignore_preflight_errors: {{ ignore_preflight_errors | tojson }}
    - require:
      - salt: join_worker_node_states_{{ n }}

join_worker_joined_{{ n }}:
  kubeadm_orch.event:
    - tag: kubeadm/join-worker/joined/{{ tag }}
    - data:
        nodes: {{ batch | tojson }}
    - require:
      - kubeadm_orch: join_worker_join_{{ n }}

join_worker_postcheck_{{ n }}:
  kubeadm_orch.nodes_registered:
    - source: {{ source | tojson }}
    - targets: {{ batch | tojson }}
    - transport: {{ transport | tojson }}
    - wait_ready: {{ wait_ready | tojson }}
    - retries: {{ health.get('retries', 30) }}
    - interval: {{ health.get('interval', 10) }}
    - require:
      - kubeadm_orch: join_worker_join_{{ n }}

join_worker_meta_{{ n }}:
  kubeadm_orch.node_meta:
    - source: {{ source | tojson }}
    - targets: {{ batch | tojson }}
    - transport: {{ transport | tojson }}
    - require:
      - kubeadm_orch: join_worker_postcheck_{{ n }}

join_worker_done_{{ n }}:
  kubeadm_orch.event:
    - tag: kubeadm/join-worker/done/{{ tag }}
    - data:
        nodes: {{ batch | tojson }}
    - require:
      - kubeadm_orch: join_worker_meta_{{ n }}

    {#- onfail treats test-mode `None` results as met: no cleanup or
        failure event on dry runs. The extra `require` keeps a batch that
        never started (previous batch failed) from being reset. #}
    {%- if not opts['test'] %}

join_worker_cleanup_{{ n }}:
  kubeadm_orch.join_cleanup:
    - source: {{ source | tojson }}
    - targets: {{ batch | tojson }}
    - transport: {{ transport | tojson }}
    - keep_failed: {{ keep_failed | tojson }}
    - require:
      - salt: join_worker_node_states_{{ n }}
    - onfail:
      - kubeadm_orch: join_worker_join_{{ n }}
      - kubeadm_orch: join_worker_postcheck_{{ n }}

join_worker_failed_{{ n }}:
  kubeadm_orch.event:
    - tag: kubeadm/join-worker/failed/{{ tag }}
    - data:
        nodes: {{ batch | tojson }}
    - require:
      - kubeadm_orch: join_worker_start_{{ n }}
    - onfail:
      - salt: join_worker_containerd_{{ n }}
      - salt: join_worker_node_states_{{ n }}
      - kubeadm_orch: join_worker_join_{{ n }}
      - kubeadm_orch: join_worker_postcheck_{{ n }}
      - kubeadm_orch: join_worker_meta_{{ n }}
    {%- endif %}
    {%- do previous.extend(batch) %}
  {%- endfor %}
{%- endif %}
