# frozen_string_literal: true

# Runs on worker-1 and worker-2 (verifier system `workers`).
artifacts = '/tmp/kubeadm-acceptance'

control 'join-worker-node' do
  title 'Joined with kubeadm.join; the join config and token are gone'

  describe file('/etc/kubernetes/kubelet.conf') do
    it { should exist }
  end

  describe service('kubelet') do
    it { should be_enabled }
    it { should be_running }
  end

  describe file('/etc/kubernetes/kubeadm/join.yaml') do
    it { should_not exist }
  end

  # The sampler must have seen `kubeadm join` for the empty token log to
  # mean anything.
  describe file("#{artifacts}/ps-kubeadm.log") do
    its('content') { should match(/kubeadm join/) }
  end

  describe file("#{artifacts}/ps-tokens.log") do
    its('size') { should eq 0 }
  end
end
