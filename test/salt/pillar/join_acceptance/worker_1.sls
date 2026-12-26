---
# Node-level labels and taints on top of the worker role. run.sh removes
# `kitchen.test/removable` from here to check that node_meta drops it.
kubeadm:
  node:
    labels:
      kitchen.test/removable: 'yes'
    taints:
      kitchen.test/dedicated:
        value: ci
        effect: NoSchedule
