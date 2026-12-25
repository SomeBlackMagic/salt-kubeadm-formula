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
  end

  describe file("#{artifacts}/reset-refused.log") do
    its('content') { should include 'confirm_reset' }
  end

  describe file("#{artifacts}/lb-refused.log") do
    its('content') { should include 'endpoint_precheck' }
  end

  describe file("#{artifacts}/event.log") do
    its('content') { should include 'kubeadm/bootstrap/done/master-1' }
  end

  describe file("#{artifacts}/repeat-refused.log") do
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