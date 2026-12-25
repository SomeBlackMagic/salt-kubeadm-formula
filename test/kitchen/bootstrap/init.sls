# -*- coding: utf-8 -*-
# vim: ft=sls
---
# Prerequisites for the orchestration acceptance scenario (applied by
# `kitchen converge` before setup.sh / run.sh). The API endpoint
# 127.0.0.2:7443 is fronted by haproxy, which setup.sh configures.
# ipvsadm lets reset.sh assert that kubeadm.reset clears IPVS rules.
kitchen-bootstrap-prerequisites:
  pkg.installed:
    - pkgs:
        - haproxy
        - openssh-server
        - ipvsadm
