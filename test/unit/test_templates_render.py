"""Rendering contract tests for the kubeadm config document templates."""


def _doc(docs, kind):
    return next(doc for doc in docs if doc.get("kind") == kind)


class TestInitTemplate:
    def test_patches_directory_is_set(self, render_template, minimal_pillar):
        docs = render_template(
            "kubeadm/files/init.yaml.jinja", minimal_pillar(role="control-plane")
        )

        init = _doc(docs, "InitConfiguration")
        assert init["patches"] == {"directory": "/etc/kubernetes/patches"}

    def test_patches_directory_follows_paths(self, render_template, minimal_pillar):
        pillar = minimal_pillar(role="control-plane")
        pillar["kubeadm"]["paths"] = {"patches_dir": "/srv/k8s/patches"}

        docs = render_template("kubeadm/files/init.yaml.jinja", pillar)

        init = _doc(docs, "InitConfiguration")
        assert init["patches"]["directory"] == "/srv/k8s/patches"

    def test_cluster_configuration_pins_kubernetes_version(
        self, render_template, minimal_pillar
    ):
        docs = render_template(
            "kubeadm/files/init.yaml.jinja", minimal_pillar(role="control-plane")
        )

        cluster = _doc(docs, "ClusterConfiguration")
        assert cluster["kubernetesVersion"] == "v1.25.16"


class TestClusterTemplate:
    def test_version_without_prefix_is_normalized(
        self, render_template, minimal_pillar
    ):
        docs = render_template(
            "kubeadm/files/cluster.yaml.jinja", minimal_pillar(version="1.31.2")
        )

        cluster = _doc(docs, "ClusterConfiguration")
        assert cluster["kubernetesVersion"] == "v1.31.2"


class TestJoinTemplate:
    @staticmethod
    def _pillar(minimal_pillar, role="worker"):
        pillar = minimal_pillar(role=role)
        pillar["kubeadm"]["_join"] = {
            "token": "abcdef.0123456789abcdef",
            "ca_cert_hashes": ["sha256:deadbeef"],
        }
        return pillar

    def test_patches_directory_is_set(self, render_template, minimal_pillar):
        docs = render_template(
            "kubeadm/files/join.yaml.jinja", self._pillar(minimal_pillar)
        )

        join = _doc(docs, "JoinConfiguration")
        assert join["patches"] == {"directory": "/etc/kubernetes/patches"}

    def test_runtime_join_data_comes_from_private_key(
        self, render_template, minimal_pillar
    ):
        docs = render_template(
            "kubeadm/files/join.yaml.jinja", self._pillar(minimal_pillar)
        )

        discovery = _doc(docs, "JoinConfiguration")["discovery"]["bootstrapToken"]
        assert discovery == {
            "apiServerEndpoint": "k8s-api.test:6443",
            "token": "abcdef.0123456789abcdef",
            "caCertHashes": ["sha256:deadbeef"],
        }

    def test_worker_has_no_control_plane_block(
        self, render_template, minimal_pillar
    ):
        docs = render_template(
            "kubeadm/files/join.yaml.jinja", self._pillar(minimal_pillar)
        )

        assert "controlPlane" not in _doc(docs, "JoinConfiguration")

    def test_node_name_defaults_to_minion_id(
        self, render_template, minimal_pillar
    ):
        docs = render_template(
            "kubeadm/files/join.yaml.jinja", self._pillar(minimal_pillar)
        )

        registration = _doc(docs, "JoinConfiguration")["nodeRegistration"]
        assert registration["name"] == "test-node"

    def test_node_name_can_be_overridden(self, render_template, minimal_pillar):
        pillar = self._pillar(minimal_pillar)
        pillar["kubeadm"]["node"]["name"] = "worker-7"

        docs = render_template("kubeadm/files/join.yaml.jinja", pillar)

        registration = _doc(docs, "JoinConfiguration")["nodeRegistration"]
        assert registration["name"] == "worker-7"

    def test_taints_are_registered_at_join(self, render_template, minimal_pillar):
        pillar = self._pillar(minimal_pillar)
        pillar["kubeadm"]["node"]["taints"] = {
            "dedicated": {"value": "ingress", "effect": "NoSchedule"}
        }

        docs = render_template("kubeadm/files/join.yaml.jinja", pillar)

        registration = _doc(docs, "JoinConfiguration")["nodeRegistration"]
        assert registration["taints"] == [
            {"key": "dedicated", "value": "ingress", "effect": "NoSchedule"}
        ]


class TestInitTemplateNodeName:
    def test_node_name_defaults_to_minion_id(
        self, render_template, minimal_pillar
    ):
        docs = render_template(
            "kubeadm/files/init.yaml.jinja", minimal_pillar(role="control-plane")
        )

        registration = _doc(docs, "InitConfiguration")["nodeRegistration"]
        assert registration["name"] == "test-node"
