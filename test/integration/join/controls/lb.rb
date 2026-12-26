# frozen_string_literal: true

# Runs on lb-1 (verifier system `lb`, salt-master + haproxy). Artifacts are
# written there by test/kitchen/join/run.sh during converge.

artifacts = '/tmp/kubeadm-acceptance'
token_re = /[a-z0-9]{6}\.[a-z0-9]{16}/

control 'join-scenario' do
  title 'Dry run, induced failure, batches and rerun observed by run.sh'

  describe file("#{artifacts}/joined") do
    it { should exist }
  end

  describe file("#{artifacts}/test-mode.log") do
    its('content') { should include 'kind: JoinConfiguration' }
    its('content') { should_not match token_re }
  end

  describe file("#{artifacts}/test-mode-event.log") do
    its('content') { should include 'kubeadm/test/join-worker/start/batch-1' }
    its('content') { should include 'kubeadm/test/join-worker/done/batch-1' }
    its('content') { should_not include 'failed/' }
  end

  describe file("#{artifacts}/failure.log") do
    its('content') { should include 'Port-10250' }
    its('content') { should include 'Reset: worker-2' }
    its('content') { should_not match token_re }
  end

  describe file("#{artifacts}/failure-event.log") do
    its('content') { should include 'kubeadm/join-worker/start/batch-1' }
    its('content') { should include 'kubeadm/join-worker/failed/batch-1' }
    its('content') { should_not include 'kubeadm/join-worker/start/batch-2' }
  end

  describe file("#{artifacts}/join.log") do
    its('content') { should_not match token_re }
  end

  %w[start joined done].each do |step|
    %w[batch-1 batch-2].each do |batch|
      describe file("#{artifacts}/join-event.log") do
        its('content') { should include "kubeadm/join-worker/#{step}/#{batch}" }
      end
    end
  end

  describe file("#{artifacts}/join-event.log") do
    its('content') { should_not include 'kubeadm/join-worker/failed/' }
  end

  describe file("#{artifacts}/rerun.log") do
    its('content') { should include 'No worker nodes to join' }
  end

  describe file("#{artifacts}/registered-refused.log") do
    its('content') { should include 'Node already registered: worker-1' }
  end
end
