---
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
    controlPlaneEndpoint: 127.0.0.2:7443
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
    role: control-plane
    advertise_address: ''
    flags: {}
    # Asserted by InSpec: patches must reach kubeadm init.
    patches:
      kube-apiserver:
        spec:
          containers:
            kube-apiserver:
              env:
                GOMAXPROCS:
                  value: '2'
      kubeletconfiguration:
        maxPods: 150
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
