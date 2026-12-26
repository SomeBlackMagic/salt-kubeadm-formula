.. _readme:

kubeadm-formula
===============

|img_travis| |img_sr| |img_pc|

.. |img_travis| image:: https://travis-ci.com/saltstack-formulas/kubeadm-formula.svg?branch=master
   :alt: Travis CI Build Status
   :scale: 100%
   :target: https://travis-ci.com/saltstack-formulas/kubeadm-formula
.. |img_sr| image:: https://img.shields.io/badge/%20%20%F0%9F%93%A6%F0%9F%9A%80-semantic--release-e10079.svg
   :alt: Semantic Release
   :scale: 100%
   :target: https://github.com/semantic-release/semantic-release
.. |img_pc| image:: https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit&logoColor=white
   :alt: pre-commit
   :scale: 100%
   :target: https://github.com/pre-commit/pre-commit

A Salt formula for preparing Kubernetes nodes managed with ``kubeadm``.
The node-install phase downloads checksum-verified, versioned binaries,
installs the kubelet systemd unit without starting it, and renders kubeadm
configuration and strategic-merge patches from pillar data.

.. contents:: **Table of Contents**
   :depth: 1

General notes
-------------

See the full `SaltStack Formulas installation and usage instructions
<https://docs.saltproject.io/en/latest/topics/development/conventions/formulas.html>`_.

If you are interested in writing or contributing to formulas, please pay attention to the `Writing Formula Section
<https://docs.saltproject.io/en/latest/topics/development/conventions/formulas.html#writing-formulas>`_.

If you want to use this formula, please pay attention to the ``FORMULA`` file and/or ``git tag``,
which contains the currently released version. This formula is versioned according to `Semantic Versioning <http://semver.org/>`_.

See `Formula Versioning Section <https://docs.saltproject.io/en/latest/topics/development/conventions/formulas.html#versioning>`_ for more details.

If you need (non-default) configuration, please refer to:

- `how to configure the formula with map.jinja <map.jinja.rst>`_
- the ``pillar.example`` file
- the `Special notes`_ section

Contributing to this repo
-------------------------

Commit messages
^^^^^^^^^^^^^^^

**Commit message formatting is significant!!**

Please see `How to contribute <https://github.com/saltstack-formulas/.github/blob/master/CONTRIBUTING.rst>`_ for more details.

pre-commit
^^^^^^^^^^

`pre-commit <https://pre-commit.com/>`_ is configured for this formula, which you may optionally use to ease the steps involved in submitting your changes.
First install  the ``pre-commit`` package manager using the appropriate `method <https://pre-commit.com/#installation>`_, then run ``bin/install-hooks`` and
now ``pre-commit`` will run automatically on each ``git commit``. ::

  $ bin/install-hooks
  pre-commit installed at .git/hooks/pre-commit
  pre-commit installed at .git/hooks/commit-msg

Special notes
-------------

The main state deliberately enables kubelet but does not start it. Cluster
bootstrap and node joins are handled by later orchestration phases.

Existing binary symlinks are not switched by ``kubeadm.binaries``. A new
version can therefore be staged safely; activation belongs to the upgrade
workflow. The two most recent installed version directories are retained.

``join.yaml`` is rendered only when a runtime join token exists. Its contents
are hidden from Salt change output.

Available states
----------------

.. contents::
   :local:

``kubeadm``
^^^^^^^^^^^

Meta-state that includes ``kubeadm.binaries``, ``kubeadm.kubelet``, and
``kubeadm.config``.

``kubeadm.binaries``
^^^^^^^^^^^^^^^^^^^^

Downloads ``kubeadm``, ``kubelet``, and ``kubectl`` into a versioned
directory and verifies each binary with the upstream SHA-256 file. Initial
symlinks are created atomically; existing symlinks are left unchanged.

``kubeadm.kubelet``
^^^^^^^^^^^^^^^^^^^

Manages the kubelet systemd unit, drop-in, and ``/etc/default/kubelet``.
The service is enabled but is never started by this state.

``kubeadm.config``
^^^^^^^^^^^^^^^^^^

Renders version-appropriate kubeadm API documents under
``/etc/kubernetes/kubeadm`` and manages the clean patch directory under
``/etc/kubernetes/patches``. See ``pillar.example`` for the complete data
shape and merge layers.

``ClusterConfiguration.kubernetesVersion`` is always taken from
``kubeadm:version``, so kubeadm never resolves the version online.
``InitConfiguration`` and ``JoinConfiguration`` point
``patches.directory`` at ``kubeadm:paths:patches_dir``; kubeadm rejects the
``--patches`` flag together with ``--config``.

``nodeRegistration.name`` is ``kubeadm:node:name``, or the minion ID when
empty: orchestration looks Nodes up by minion ID.

``join.yaml`` is not rendered here: it carries a bootstrap token, see
``kubeadm.join``.

``kubeadm.join``
^^^^^^^^^^^^^^^^

Joins the node; applied only by ``orch.kubeadm.join-worker``, which passes a
fresh bootstrap token and the CA hash through the ``kubeadm:_join`` step
pillar. Without it the state refuses. ``kubeadm.joined`` writes
``/etc/kubernetes/kubeadm/join.yaml`` (mode ``0600``), runs
``kubeadm join phase preflight`` and ``kubeadm join --config`` and removes the
file afterwards, also on failure. The token never appears on a command line;
it is redacted from state output, and ``test=True`` shows the rendered
JoinConfiguration with the token redacted. A node with
``/etc/kubernetes/kubelet.conf`` is left alone.

``kubeadm.reset``
^^^^^^^^^^^^^^^^^

Destructive recovery after a failed init: ``kubeadm reset -f``, removal of
``/etc/kubernetes``, ``/var/lib/etcd`` and ``/etc/cni/net.d``, iptables flush
and ``ipvsadm --clear`` (when ``ipvsadm`` is installed). Refused unless the
pillar contains ``kubeadm:confirm_reset: true``:

.. code-block:: bash

  salt master-1 state.apply kubeadm.reset pillar='{"kubeadm": {"confirm_reset": true}}'

Orchestration
-------------

``orch.kubeadm.bootstrap``
^^^^^^^^^^^^^^^^^^^^^^^^^^

Creates the first control-plane node; other nodes are added by join
scenarios.

.. code-block:: bash

  salt-run saltutil.sync_all   # runners and master-side kubeadm_orch states
  salt-run state.orchestrate orch.kubeadm.bootstrap

The orchestration uses ``_runners/kubeadm.py`` and the master-side
``_states/kubeadm_orch.py``; both must be synced to the master
(``saltutil.sync_runners`` and ``saltutil.sync_states``), otherwise rendering
fails with an unknown runner or state.

Steps: cluster guard → ``controlPlaneEndpoint`` precheck → containerd →
``kubeadm`` node states → preflight and image pull → ``kubeadm init`` →
health (``/readyz``, etcd). Node Ready is not required: no CNI is installed
yet.

The guard is fail-closed. It refuses when ``/readyz`` answers through
``controlPlaneEndpoint`` or any master has ``admin.conf`` or an etcd
manifest, and also when any master in the nodegroup cannot be checked
(no reply, salt-ssh error).

Progress events, tag ``kubeadm/bootstrap/<step>/<node>``:

=============== ==============================================================
Step            Sent after
=============== ==============================================================
``start``       guard and endpoint precheck passed
``node-states`` containerd and kubeadm node states applied
``preflight``   preflight checks and image pull
``init``        ``kubeadm init``
``healthy``     health checks passed
``done``        same as ``healthy``; hook point for a GitOps bootstrap reactor
``failed``      any step after the guard failed (not sent under ``test=True``)
=============== ==============================================================

With ``kubeadm:orchestrate:init_dry_run: true`` a ``test=True`` bootstrap
also runs ``kubeadm init --dry-run`` with the rendered config on the init
node (preflight included) and reports the result; its temporary files are
removed. It is skipped while kubeadm is not installed on the node yet, so
apply the ``kubeadm`` node states first if you need it.

Under ``test=True`` the endpoint precheck still runs and the step events are
still sent, but with a ``test`` segment and ``data.test: true``, e.g.
``kubeadm/test/bootstrap/done/master-1``. Reactors bound to
``kubeadm/bootstrap/...`` therefore never fire on a dry run.

Watch them with ``salt-run state.event 'kubeadm/bootstrap/*' pretty=True``.

``orch.kubeadm.join-worker``
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Joins worker nodes in batches.

.. code-block:: bash

  salt-run state.orchestrate orch.kubeadm.join-worker
  salt-run state.orchestrate orch.kubeadm.join-worker \
    pillar='{"kubeadm": {"orchestrate": {"join_worker": {"targets": ["worker-1"]}}}}'

Source: ``kubeadm:orchestrate:source_ip`` or the first healthy master
(``admin.conf``, local ``/readyz``, etcd health; Node Ready is not required
before a CNI exists). Targets: ``join_worker:targets``, or members of the
workers nodegroup without a Node object; ``kubeadm:orchestrate:decommissioned``
is always skipped. An existing Node of a target refuses the join (use
node removal first) unless ``replace: true``, which deletes it only when it is
NotReady.

Per batch: event ``start`` → containerd → ``kubeadm`` node states → join with
a fresh token (TTL 15 minutes, deleted after the batch) → event ``joined`` →
postcheck (kubelet running, ``kubelet.conf``, Node registered; Ready only with
``wait_ready``) → labels and taints → event ``done``. Tags are
``kubeadm/join-worker/<step>/batch-<n>`` with ``data.nodes``.

Options under ``kubeadm:orchestrate:join_worker``:

=============== ======= ======================================================
Key             Default Meaning
=============== ======= ======================================================
``targets``     ``[]``  explicit nodes; empty = nodegroup members not joined
``batch_size``  ``5``   nodes per batch, joined in parallel
``fail_fast``   true    a failed batch stops the following ones
``max_fail``    ``0``   with ``fail_fast: false``: failed nodes tolerated
                        before the next batch is refused
``keep_failed`` false   keep failed workers as they are for debugging
``wait_ready``  false   require Node Ready (only once a CNI is installed)
``replace``     false   delete an existing NotReady Node of a target
=============== ======= ======================================================

On failure the workers of the batch that did not join are reset
(``kubeadm.reset``) and their Node objects deleted, unless ``keep_failed``;
event ``failed`` is sent. Workers that joined are never touched.

Labels and taints come from ``kubeadm:roles:<role>`` and ``kubeadm:node``
(``null`` removes a role value). They are applied from the source master with
``kubectl``: NodeRestriction forbids kubelet to set ``node-role.kubernetes.io/``
labels. Taints are also registered by kubelet at join, so nothing schedules
early. The keys the formula owns are recorded in the Node annotations
``kubeadm.salt/managed-labels`` and ``kubeadm.salt/managed-taints``; a key
removed from pillar is removed from the Node only if listed there, so labels
set by others are left alone.

Under ``test=True`` no token is issued and nothing is changed: the output
shows the source and targets, node state diffs, the rendered
JoinConfiguration (token redacted) and pending label changes.

The token is passed to the nodes through the step pillar, so it ends up in
the master job cache and, over salt-ssh, in the state package on the node;
it is deleted from the cluster right after its batch.

Load balancer requirements
~~~~~~~~~~~~~~~~~~~~~~~~~~

``kubeadm init`` talks to the new cluster through ``controlPlaneEndpoint``
right after the local apiserver starts, so the load balancer must be ready
before bootstrap:

* the backend pool contains **all** future control-plane nodes on port
  ``6443``, not only the init node;
* the health check is HTTPS ``GET /readyz`` expecting ``200`` (TLS without
  certificate verification, or with the cluster CA once it exists), so
  backends that are not initialized yet stay out of rotation;
* the endpoint resolves and accepts TCP connections from the Salt master,
  which the orchestration checks before touching any node.

Testing
-------

Linux testing is done with ``kitchen-salt``.

Requirements
^^^^^^^^^^^^

* Ruby
* Docker

.. code-block:: bash

   $ gem install bundler
   $ bundle install
   $ bin/kitchen test [platform]

Where ``[platform]`` is a platform name defined in ``kitchen.yml``, for
example ``debian-13-3008-5``.

``bin/kitchen converge``
^^^^^^^^^^^^^^^^^^^^^^^^

Creates the docker instance and runs the ``kubeadm`` main state, ready for testing.

``bin/kitchen verify``
^^^^^^^^^^^^^^^^^^^^^^

Runs the ``inspec`` tests on the actual instance.

``bin/kitchen destroy``
^^^^^^^^^^^^^^^^^^^^^^^

Removes the docker instance.

``bin/kitchen test``
^^^^^^^^^^^^^^^^^^^^

Runs all of the stages above in one go: i.e. ``destroy`` + ``converge`` + ``verify`` + ``destroy``.

``bin/kitchen login``
^^^^^^^^^^^^^^^^^^^^^

Gives you SSH access to the instance for manual testing.

Multi-node stand (worker join)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

``kitchen.terraform.yml`` tests ``orch.kubeadm.join-worker`` on three
Proxmox VMs (``master-1``, ``worker-1``, ``worker-2``) cloned from the same
templates as ``kitchen.yml``. It needs OpenTofu or Terraform >= 1.6 and its
own Gemfile, because ``kitchen-terraform`` pins ``test-kitchen < 4``:

.. code-block:: bash

   $ export BUNDLE_GEMFILE=test/terraform/Gemfile KITCHEN_YAML=kitchen.terraform.yml
   $ bundle install
   $ bundle exec kitchen test join-debian-13-3008-5      # salt-minion
   $ bundle exec kitchen test join-ssh-debian-13-3008-5  # salt-ssh

* ``converge`` clones the VMs (``test/terraform/join``), then
  ``test/kitchen/join/stand.sh`` ships the formula, makes ``master-1`` the
  Salt master and runs ``test/kitchen/join/run.sh`` there: bootstrap, dry
  run, induced join failure, join in batches, rerun, label reconciliation.
* ``verify`` runs ``test/integration/join`` on every VM.
* The Proxmox URL and API token are read from ``kitchen.local.yml`` (or
  ``PROXMOX_URL``/``PROXMOX_TOKEN_ID``/``PROXMOX_TOKEN_SECRET``) and passed
  to the ``bpg/proxmox`` provider through its environment variables only.
  The Terraform state stays in ``test/terraform/join`` and is git-ignored.
