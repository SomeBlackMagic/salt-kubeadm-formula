# frozen_string_literal: true

# Artifacts are written by test/kitchen/bootstrap/run.sh during converge.
artifacts = '/tmp/kubeadm-acceptance'
transport = file("#{artifacts}/transport").content.to_s.strip
kubectl = '/usr/local/bin/kubectl --kubeconfig /etc/kubernetes/admin.conf'

control 'bootstrap-scenario' do
  title 'Orchestration guards and events observed by run.sh'

  describe file("#{artifacts}/transport") do
    its('content') { should match(/^(minion|ssh)$/) }
  end

  describe file("#{artifacts}/test-mode.log") do
    its('content') { should include 'InitConfiguration' }
    its('content') { should include 'controlPlaneEndpoint 127.0.0.2:7443 is reachable' }
  end

  %w[start node-states preflight init healthy done].each do |step|
    describe file("#{artifacts}/test-mode-event.log") do
      its('content') { should include "kubeadm/test/bootstrap/#{step}/master-1" }
    end
  end

  describe file("#{artifacts}/reset-refused.log") do
    its('content') { should include 'confirm_reset' }
  end

  describe file("#{artifacts}/unverified-refused.log") do
    its('content') { should include 'Unable to verify' }
    its('content') { should_not match(/cluster exists/i) }
  end

  describe file("#{artifacts}/test-mode-dry-run.log") do
    its('content') { should include 'kubeadm init --dry-run passed' }
  end

  describe file("#{artifacts}/lb-refused.log") do
    its('content') { should include 'endpoint_precheck' }
  end

  describe file("#{artifacts}/lb-refused-event.log") do
    its('content') { should include 'kubeadm/bootstrap/failed/master-1' }
  end

  %w[start node-states preflight init healthy done].each do |step|
    describe file("#{artifacts}/event.log") do
      its('content') { should include "kubeadm/bootstrap/#{step}/master-1" }
    end
  end

  describe file("#{artifacts}/repeat-refused.log") do
    its('content') { should match(/cluster exists/i) }
  end

  describe file("#{artifacts}/repeat-lb-down-refused.log") do
    its('content') { should match(/cluster exists/i) }
  end
end

control 'bootstrap-control-plane' do
  title 'First control-plane node is initialized and healthy'

  describe file('/etc/kubernetes/admin.conf') do
    it { should be_file }
    its('content') { should include 'server: https://127.0.0.2:7443' }
  end

  %w[kube-apiserver kube-controller-manager kube-scheduler etcd].each do |pod|
    describe file("/etc/kubernetes/manifests/#{pod}.yaml") do
      it { should be_file }
    end
  end

  %w[containerd kubelet].each do |svc|
    describe service(svc) do
      it { should be_enabled }
      it { should be_running }
    end
  end

  describe command("#{kubectl} get --raw /readyz") do
    its('exit_status') { should eq 0 }
    its('stdout') { should eq 'ok' }
  end

  describe command("#{kubectl} get nodes -o name") do
    its('exit_status') { should eq 0 }
    its('stdout.lines.count') { should eq 1 }
  end
end

control 'bootstrap-init-config' do
  title 'kubeadm init uses the pinned version and the node patches'

  describe file('/etc/kubernetes/kubeadm/init.yaml') do
    its('content') { should match(/^kubernetesVersion: v1\.25\.16$/) }
    its('content') { should include 'directory: /etc/kubernetes/patches' }
  end

  describe file('/etc/kubernetes/manifests/kube-apiserver.yaml') do
    its('content') { should include 'GOMAXPROCS' }
  end

  describe file('/var/lib/kubelet/config.yaml') do
    its('content') { should match(/^maxPods: 150$/) }
  end
end

control 'bootstrap-addons' do
  title 'Addons follow kubeadm:addons:*:managed_by'

  describe command("#{kubectl} -n kube-system get deployment coredns") do
    its('exit_status') { should eq 0 }
  end

  # setup.sh switches kube_proxy to `managed_by: external` for salt-ssh
  kube_proxy = command("#{kubectl} -n kube-system get daemonset kube-proxy")
  if transport == 'ssh'
    describe kube_proxy do
      its('exit_status') { should_not eq 0 }
    end
  else
    describe kube_proxy do
      its('exit_status') { should eq 0 }
    end
  end
end
