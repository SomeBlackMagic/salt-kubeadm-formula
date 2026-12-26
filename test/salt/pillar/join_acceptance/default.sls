---
# @LB_IP@ and the transport are filled in by test/kitchen/join/setup.sh.
containerd:
  components:
    cni:
      enabled: true
    crictl:
      enabled: true
  kernel:
    enabled: true

kubeadm:
  version: v1.25.16
  arch: amd64
  cluster:
    clusterName: kitchen
    # haproxy on lb-1 (LXC) in front of the apiserver on master-1
    controlPlaneEndpoint: '@LB_IP@:7443'
    networking:
      serviceSubnet: 10.96.0.0/12
      podSubnet: 10.244.0.0/16
      dnsDomain: cluster.local
  kubelet:
    cgroupDriver: systemd
    clusterDNS:
      - 10.96.0.10
    clusterDomain: cluster.local
  node:
    advertise_address: ''
    flags: {}
    patches: {}
  roles:
    worker:
      labels:
        node-role.kubernetes.io/worker: ''
        kitchen.test/pool: general
      taints: {}
  addons:
    kube_proxy:
      managed_by: kubeadm
    coredns:
      managed_by: kubeadm
  orchestrate:
    transport: minion
    nodegroups:
      masters: k8s-masters
      workers: k8s-workers
    source_ip: master-1
    decommissioned: []
    health:
      retries: 30
      interval: 2
