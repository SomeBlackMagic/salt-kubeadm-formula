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
    def test_patches_directory_is_set(self, render_template, minimal_pillar):
        pillar = minimal_pillar()
        pillar["kubeadm"]["join"] = {
            "token": "abcdef.0123456789abcdef",
            "ca_cert_hash": "sha256:deadbeef",
        }

        docs = render_template("kubeadm/files/join.yaml.jinja", pillar)

        join = _doc(docs, "JoinConfiguration")
        assert join["patches"] == {"directory": "/etc/kubernetes/patches"}
