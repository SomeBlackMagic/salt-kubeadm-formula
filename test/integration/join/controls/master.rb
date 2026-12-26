# frozen_string_literal: true

# Runs on master-1 (verifier system `master`): the cluster as kubectl and
# kubeadm see it, and the argv samples of master-1. The scenario logs live on
# lb-1 (controls/lb.rb).
require 'json'

artifacts = '/tmp/kubeadm-acceptance'
kubectl = '/usr/local/bin/kubectl --kubeconfig /etc/kubernetes/admin.conf'

control 'join-tokens' do
  title 'No formula bootstrap token survives; no token in argv'

  describe command('/usr/local/bin/kubeadm token list') do
    its('exit_status') { should eq 0 }
    its('stdout') { should_not include 'orch.kubeadm.join-worker' }
  end

  describe file("#{artifacts}/ps-tokens.log") do
    its('size') { should eq 0 }
  end
end

control 'join-nodes' do
  title 'master-1, worker-1 and worker-2 registered under their minion IDs'

  nodes = JSON.parse(command("#{kubectl} get nodes -o json").stdout)
  by_name = nodes.fetch('items', []).to_h { |n| [n['metadata']['name'], n] }

  describe by_name.keys.sort do
    it { should eq %w[master-1 worker-1 worker-2] }
  end

  %w[worker-1 worker-2].each do |name|
    labels = by_name.dig(name, 'metadata', 'labels') || {}
    describe "#{name} role labels" do
      subject { labels }
      its(['node-role.kubernetes.io/worker']) { should eq '' }
      its(['kitchen.test/pool']) { should eq 'general' }
    end
  end

  w1 = by_name.fetch('worker-1', {})
  w1_labels = w1.dig('metadata', 'labels') || {}
  w1_managed = w1.dig('metadata', 'annotations', 'kubeadm.salt/managed-labels').to_s
  w1_taints = (w1.dig('spec', 'taints') || []).map do |t|
    "#{t['key']}=#{t['value']}:#{t['effect']}"
  end
  w2_taints = (by_name.dig('worker-2', 'spec', 'taints') || []).map { |t| t['key'] }

  describe 'worker-1 after the label was removed from the pillar' do
    subject { w1_labels }
    it { should_not have_key 'kitchen.test/removable' }
    its(['kitchen.test/foreign']) { should eq 'keep' }
  end

  describe 'worker-1 managed-labels annotation' do
    subject { w1_managed }
    it { should include 'kitchen.test/pool' }
    it { should_not include 'kitchen.test/removable' }
    it { should_not include 'kitchen.test/foreign' }
  end

  describe 'worker-1 taints' do
    subject { w1_taints }
    it { should include 'kitchen.test/dedicated=ci:NoSchedule' }
  end

  describe 'worker-2 taints' do
    subject { w2_taints }
    it { should_not include 'kitchen.test/dedicated' }
  end
end
