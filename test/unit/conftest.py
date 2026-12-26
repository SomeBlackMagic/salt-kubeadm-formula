"""Shared fixtures for kubeadm formula unit tests."""

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import jinja2
import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "_modules" / "kubeadm_util.py"
STATE_MODULE_PATH = ROOT / "_states" / "kubeadm.py"
RUNNER_MODULE_PATH = ROOT / "_runners" / "kubeadm.py"


def _load_utility():
    if not MODULE_PATH.is_file():
        pytest.fail(f"Required module does not exist yet: {MODULE_PATH}")
    spec = importlib.util.spec_from_file_location("kubeadm_util", MODULE_PATH)
    if spec is None or spec.loader is None:
        pytest.fail(f"Unable to load module spec from: {MODULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def kubeadm_util():
    """Load the execution module without requiring the Salt loader."""
    return _load_utility()


@pytest.fixture
def state_mod():
    """Load the custom kubeadm state with isolated Salt loader globals."""
    if not STATE_MODULE_PATH.is_file():
        pytest.fail(f"Required state module does not exist yet: {STATE_MODULE_PATH}")
    spec = importlib.util.spec_from_file_location(
        "kubeadm_state", STATE_MODULE_PATH
    )
    if spec is None or spec.loader is None:
        pytest.fail(f"Unable to load module spec from: {STATE_MODULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.__opts__ = {"test": False}
    module.__salt__ = {
        "cmd.run": MagicMock(),
        "cmd.run_all": MagicMock(),
        "file.file_exists": MagicMock(return_value=False),
        "file.read": MagicMock(),
        "http.query": MagicMock(),
        "service.status": MagicMock(),
    }
    return module


@pytest.fixture
def salt_render():
    """Render map.jinja with the small subset of Salt that it consumes."""

    def render(pillar):
        utility = _load_utility()

        def pillar_get(path, default=None):
            value = pillar
            for part in path.split(":"):
                if not isinstance(value, dict) or part not in value:
                    return default
                value = value[part]
            return value

        def slsutil_renderer(path=None, **_kwargs):
            relative_path = str(path).removeprefix("salt://")
            with (ROOT / relative_path).open(encoding="utf-8") as stream:
                return yaml.safe_load(stream)

        salt = {
            "pillar.get": pillar_get,
            "slsutil.renderer": slsutil_renderer,
            "kubeadm_util.merge_layers": utility.merge_layers,
            "kubeadm_util.check_denylist": utility.check_denylist,
            "log.debug": lambda _message: None,
        }
        environment = jinja2.Environment(
            loader=jinja2.FileSystemLoader(ROOT),
            extensions=["jinja2.ext.do"],
            undefined=jinja2.StrictUndefined,
        )
        environment.globals.update(salt=salt, pillar=pillar)
        environment.globals["raise"] = lambda message: (
            _ for _ in ()
        ).throw(RuntimeError(message))
        wrapper = environment.from_string(
            "{% from 'kubeadm/map.jinja' import kubeadm with context %}"
            "{{ kubeadm | tojson }}"
        )
        return json.loads(wrapper.render())

    return render


@pytest.fixture
def minimal_pillar():
    """Return a factory for the smallest valid Phase 1 pillar."""

    def build(version="v1.25.16", arch="amd64", role="worker"):
        return {
            "kubeadm": {
                "version": version,
                "arch": arch,
                "cluster": {
                    "clusterName": "test",
                    "controlPlaneEndpoint": "k8s-api.test:6443",
                    "networking": {
                        "serviceSubnet": "10.96.0.0/12",
                        "podSubnet": "10.244.0.0/16",
                        "dnsDomain": "cluster.local",
                    },
                },
                "kubelet": {
                    "clusterDNS": ["10.96.0.10"],
                    "clusterDomain": "cluster.local",
                },
                "node": {
                    "role": role,
                    "advertise_address": "10.0.0.12",
                    "flags": {},
                    "patches": {},
                },
            }
        }

    return build


def _pillar_getter(pillar):
    def pillar_get(path, default=None):
        value = pillar
        for part in path.split(":"):
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return value

    return pillar_get


def _slsutil_renderer(path=None, **_kwargs):
    relative_path = str(path).removeprefix("salt://")
    with (ROOT / relative_path).open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def _salt_functions(pillar, utility):
    """Salt execution functions shared by SLS and orchestrate renders."""
    return {
        "pillar.get": _pillar_getter(pillar),
        "slsutil.renderer": _slsutil_renderer,
        "kubeadm_util.merge_layers": utility.merge_layers,
        "kubeadm_util.check_denylist": utility.check_denylist,
        "kubeadm_util.to_k8s": utility.to_k8s,
        "kubeadm_util.extra_args": utility.extra_args,
        "kubeadm_util.stale_version_dirs": utility.stale_version_dirs,
        "log.debug": lambda _message: None,
    }


def _recorded(name, fun, calls):
    def wrapper(*args, **kwargs):
        calls.append((name, args, kwargs))
        return fun(*args, **kwargs)

    return wrapper


def _environment(salt, pillar, opts=None):
    environment = jinja2.Environment(
        loader=jinja2.FileSystemLoader(ROOT),
        extensions=["jinja2.ext.do"],
        undefined=jinja2.StrictUndefined,
    )
    environment.filters["yaml"] = lambda value, *_args, **_kwargs: yaml.safe_dump(
        value, sort_keys=False
    ).rstrip()
    environment.globals.update(
        salt=salt, pillar=pillar, opts=opts or {}, grains={"id": "test-node"}
    )
    environment.globals["raise"] = lambda message: (
        _ for _ in ()
    ).throw(RuntimeError(message))
    return environment


def _render_states(environment, sls):
    """Render an SLS and flatten its states into assertion-friendly mappings."""
    sls_path = ROOT / f"{sls.removesuffix('.sls')}.sls"
    if not sls_path.is_file():
        pytest.fail(f"Required SLS does not exist yet: {sls_path}")
    rendered = environment.get_template(str(sls_path.relative_to(ROOT))).render()
    data = yaml.safe_load(rendered) or {}

    states = []
    for state_id, body in data.items():
        if state_id in {"include", "extend", "exclude"}:
            continue
        if not isinstance(body, dict):
            continue
        for function, arguments in body.items():
            state = {"id": state_id, "fun": function}
            for argument in arguments or []:
                if isinstance(argument, dict):
                    state.update(argument)
            state.setdefault("name", state_id)
            states.append(state)
    return states


@pytest.fixture
def render_sls():
    """Render a node SLS with a minimal Salt function set."""

    def render(sls, pillar, *, linked_paths=(), calls=None):
        """``calls``: a list that collects ``(function, args, kwargs)``."""
        linked_paths = set(linked_paths)
        salt = _salt_functions(pillar, _load_utility())
        salt.update({
            "file.directory_exists": lambda _path: False,
            "file.find": lambda _path, **_kwargs: [],
            "file.is_link": lambda path: path in linked_paths,
        })
        if calls is not None:
            salt = {name: _recorded(name, fun, calls) for name, fun in salt.items()}
        return _render_states(_environment(salt, pillar), sls)

    return render


@pytest.fixture
def render_template():
    """Render a file template and parse its YAML documents."""

    def render(template, pillar):
        salt = _salt_functions(pillar, _load_utility())
        environment = _environment(salt, pillar)
        rendered = environment.get_template(template).render()
        return [doc for doc in yaml.safe_load_all(rendered) if doc]

    return render


@pytest.fixture
def orch_pillar():
    """Return a factory for a master-side bootstrap orchestrate pillar."""

    def build(transport="minion", version="v1.25.16"):
        return {
            "kubeadm": {
                "version": version,
                "cluster": {
                    "clusterName": "test",
                    "controlPlaneEndpoint": "k8s-api.test:6443",
                },
                "addons": {
                    "kube_proxy": {"managed_by": "kubeadm"},
                    "coredns": {"managed_by": "kubeadm"},
                },
                "orchestrate": {
                    "transport": transport,
                    "nodegroups": {
                        "masters": "k8s-masters",
                        "workers": "k8s-workers",
                    },
                    "source_ip": None,
                    "decommissioned": [],
                    "health": {"retries": 30, "interval": 10},
                },
            }
        }

    return build


@pytest.fixture
def render_orch():
    """Render an orchestrate SLS with render-time runner calls mocked."""

    def render(sls, pillar, *, cluster_exists=False, init_node="master-1",
               test=False, runners=None):
        runner_results = {
            "kubeadm.cluster_exists": cluster_exists,
            "kubeadm.pick_init_node": init_node,
            "kubeadm.pick_source": init_node,
            "kubeadm.join_plan": {"source": init_node, "targets": []},
        }
        runner_results.update(runners or {})

        def saltutil_runner(name, *_args, **_kwargs):
            if name not in runner_results:
                raise KeyError(f"Unexpected render-time runner call: {name}")
            result = runner_results[name]
            return result(*_args, **_kwargs) if callable(result) else result

        salt = _salt_functions(pillar, _load_utility())
        salt["saltutil.runner"] = saltutil_runner
        environment = _environment(salt, pillar, opts={"test": test})
        return _render_states(environment, sls)

    return render


@pytest.fixture
def orch_state_mod():
    """Load the master-side orchestration state with Salt event mocked."""
    path = ROOT / "_states" / "kubeadm_orch.py"
    if not path.is_file():
        pytest.fail(f"Required state module does not exist yet: {path}")
    fake_salt = MagicMock(name="salt")
    fake_modules = {
        "salt": fake_salt,
        "salt.utils": fake_salt.utils,
        "salt.utils.event": fake_salt.utils.event,
    }
    with patch.dict(sys.modules, fake_modules):
        spec = importlib.util.spec_from_file_location("kubeadm_orch_state", path)
        if spec is None or spec.loader is None:
            pytest.fail(f"Unable to load module spec from: {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    module.__opts__ = {"test": False, "sock_dir": "/var/run/salt/master"}
    module.__salt__ = {"saltutil.runner": MagicMock(return_value=True)}
    return module


@pytest.fixture
def runner_mod():
    """Load the kubeadm runner with Salt client modules replaced by mocks."""
    if not RUNNER_MODULE_PATH.is_file():
        pytest.fail(f"Required runner does not exist yet: {RUNNER_MODULE_PATH}")
    fake_salt = MagicMock(name="salt")
    fake_modules = {
        "salt": fake_salt,
        "salt.client": fake_salt.client,
        "salt.client.ssh": fake_salt.client.ssh,
        "salt.client.ssh.client": fake_salt.client.ssh.client,
        "salt.utils": fake_salt.utils,
        "salt.utils.minions": fake_salt.utils.minions,
    }
    with patch.dict(sys.modules, fake_modules):
        spec = importlib.util.spec_from_file_location(
            "kubeadm_runner", RUNNER_MODULE_PATH
        )
        if spec is None or spec.loader is None:
            pytest.fail(f"Unable to load module spec from: {RUNNER_MODULE_PATH}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    module.__opts__ = {"test": False}
    module.__pillar__ = {
        "kubeadm": {"cluster": {"controlPlaneEndpoint": "k8s-api.test:6443"}}
    }
    return module
