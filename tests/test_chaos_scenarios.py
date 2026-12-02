"""Consistency and safety checks for the chaos scenarios in scenarios/chaos/ and for the
Chaos Mesh installation of make chaos-install."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from kube_triage_agent.agent.subject import KNOWN_ALERTS
from kube_triage_agent.evaluation.scenarios import (
    CHAOS_API_VERSION,
    ESCAPING_FIELDS,
    EXPERIMENT_KINDS,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
CHAOS_DIR = REPO_ROOT / "scenarios" / "chaos"
DEMO_APP = CHAOS_DIR / "demo-app.yaml"
ALERT_RULES = REPO_ROOT / "deploy" / "monitoring" / "alert-rules.yaml"
CATEGORIES = REPO_ROOT / "scenarios" / "categories.yaml"
CHAOS_MESH_VALUES = REPO_ROOT / "deploy" / "chaos-mesh" / "values.yaml"
LIB = REPO_ROOT / "scripts" / "lib.sh"
CHAOS_NAMESPACE = "chaos-demo"
INJECT_ANNOTATION = "chaos-mesh.org/inject"
PROTECTED_NAMESPACES = ("kube-system", "monitoring", "kube-triage", "chaos-mesh")
REQUIRED_FILES = ("experiment.yaml", "README.md", "expected.yaml")
SCENARIO_DIRS = sorted(path for path in CHAOS_DIR.iterdir() if path.is_dir())
# Key facts that come from the running cluster instead of the manifests, with the reason.
RUNTIME_FACTS = {"137": "the exit code of a container that a SIGKILL stopped"}
# The longest fault that an experiment may inject.
MAX_DURATION_SECONDS = 10 * 60
# The largest memory that a memory stressor may try to allocate.
MAX_STRESS_BYTES = 64 * 1024 * 1024
_DURATION = re.compile(r"^(\d+)(s|m)$")
_SIZE = re.compile(r"^(\d+)(MiB|Mi)$")


def load_documents(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as stream:
        return [document for document in yaml.safe_load_all(stream) if document]


def load_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def demo_app() -> list[dict[str, Any]]:
    return load_documents(DEMO_APP)


def deployments() -> dict[str, dict[str, Any]]:
    return {doc["metadata"]["name"]: doc for doc in demo_app() if doc["kind"] == "Deployment"}


def container(deployment: str) -> dict[str, Any]:
    (item,) = deployments()[deployment]["spec"]["template"]["spec"]["containers"]
    return dict(item)


def alert_names() -> set[str]:
    groups = load_yaml(ALERT_RULES)["spec"]["groups"]
    return {rule["alert"] for group in groups for rule in group["rules"] if "alert" in rule}


def category_names() -> set[str]:
    return {category["name"] for category in load_yaml(CATEGORIES)["categories"]}


def seconds(duration: str) -> int:
    match = _DURATION.match(duration)
    assert match, f"Use a duration in seconds or minutes, such as 10m, not {duration}"
    return int(match[1]) * (60 if match[2] == "m" else 1)


def selectors(value: Any) -> list[dict[str, Any]]:
    """Return every selector in a nested experiment, such as in the target of a NetworkChaos."""
    found: list[dict[str, Any]] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "selector" and isinstance(item, dict):
                found.append(item)
            found += selectors(item)
    elif isinstance(value, list):
        for item in value:
            found += selectors(item)
    return found


def chaos_specs(document: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return the kind and spec of each fault of an experiment, also inside a Workflow."""
    if document["kind"] != "Workflow":
        return [(document["kind"], document["spec"])]
    specs = []
    for template in document["spec"]["templates"]:
        source = template.get("schedule", template)
        for kind in ("NetworkChaos", "PodChaos", "StressChaos"):
            key = kind[0].lower() + kind[1:]
            if key in source:
                specs.append((kind, source[key]))
    return specs


# the demo app


def test_the_demo_app_creates_its_namespace_for_chaos_mesh() -> None:
    (namespace,) = [doc for doc in demo_app() if doc["kind"] == "Namespace"]

    assert namespace["metadata"]["name"] == CHAOS_NAMESPACE
    assert namespace["metadata"]["annotations"] == {INJECT_ANNOTATION: "enabled"}
    others = [doc for doc in demo_app() if doc["kind"] != "Namespace"]
    assert {doc["metadata"]["namespace"] for doc in others} == {CHAOS_NAMESPACE}


def test_the_demo_app_has_a_frontend_and_a_backend_with_services() -> None:
    services = {doc["metadata"]["name"]: doc for doc in demo_app() if doc["kind"] == "Service"}

    assert set(deployments()) == {"frontend", "backend"}
    assert set(services) == {"frontend", "backend"}
    for name, service in services.items():
        labels = deployments()[name]["spec"]["template"]["metadata"]["labels"]
        assert service["spec"]["selector"].items() <= labels.items()


def test_the_readiness_of_the_frontend_depends_on_the_backend() -> None:
    probe = container("frontend")["readinessProbe"]["exec"]["command"]

    assert any(part.startswith("http://backend:") for part in probe)


@pytest.mark.parametrize("name", ["frontend", "backend"])
def test_the_demo_app_runs_without_root_and_with_limits(name: str) -> None:
    pod = deployments()[name]["spec"]["template"]["spec"]
    item = container(name)

    assert pod["securityContext"]["runAsNonRoot"] is True
    assert item["securityContext"]["allowPrivilegeEscalation"] is False
    assert item["securityContext"]["capabilities"] == {"drop": ["ALL"]}
    assert {"cpu", "memory"} <= item["resources"]["requests"].keys()
    assert "memory" in item["resources"]["limits"]


# the scenarios


def test_chaos_scenarios_exist() -> None:
    assert [path.name for path in SCENARIO_DIRS] == [
        "backend-partition",
        "container-kill",
        "memory-stress",
    ]


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_scenario_has_required_files(scenario_dir: Path) -> None:
    for name in REQUIRED_FILES:
        assert (scenario_dir / name).is_file(), f"{scenario_dir.name} is missing {name}"


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_expected_result_references_known_names(scenario_dir: Path) -> None:
    expected = load_yaml(scenario_dir / "expected.yaml")
    alerts = alert_names()

    assert expected["scenario"] == scenario_dir.name
    assert expected["namespace"] == CHAOS_NAMESPACE
    assert expected["workload"] in deployments()
    assert expected["alert"] in alerts & KNOWN_ALERTS
    assert expected["alert_labels"] == {}
    assert set(expected["related_alerts"]) <= alerts
    assert expected["alert"] not in expected["related_alerts"]
    assert expected["root_cause_category"] in category_names()


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_expected_result_lists_acceptable_categories_and_key_facts(scenario_dir: Path) -> None:
    expected = load_yaml(scenario_dir / "expected.yaml")
    acceptable = expected["acceptable_categories"]

    assert expected["root_cause_category"] in acceptable
    assert len(acceptable) == len(set(acceptable))
    assert set(acceptable) <= category_names()
    # unknown is acceptable only for a scenario whose evidence cannot name the cause, and
    # then it is the only acceptable category, which the README explains.
    if "unknown" in acceptable:
        assert acceptable == ["unknown"]
        readme = (scenario_dir / "README.md").read_text(encoding="utf-8")
        assert "## Why the expected category is `unknown`" in readme
    assert expected["key_facts"]


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_key_facts_can_be_observed_in_the_cluster(scenario_dir: Path) -> None:
    expected = load_yaml(scenario_dir / "expected.yaml")
    objects = (
        DEMO_APP.read_text(encoding="utf-8") + (scenario_dir / "experiment.yaml").read_text()
    ).lower()

    for fact in expected["key_facts"]:
        assert fact.lower() in objects or fact in RUNTIME_FACTS, fact


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_readme_lists_the_expected_result(scenario_dir: Path) -> None:
    expected = load_yaml(scenario_dir / "expected.yaml")
    readme = (scenario_dir / "README.md").read_text(encoding="utf-8")

    assert f"| Alert | `{expected['alert']}` |" in readme
    assert f"`{expected['root_cause_category']}`" in readme
    facts = ", ".join(f"`{fact}`" for fact in expected["key_facts"])
    assert f"| Key facts | {facts} |" in readme
    assert f'make eval ARGS="--model fake --scenario {scenario_dir.name}"' in readme
    assert f"scenarios/chaos/{scenario_dir.name}/experiment.yaml" in readme


# the experiments


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_experiment_is_a_supported_chaos_mesh_experiment(scenario_dir: Path) -> None:
    (document,) = load_documents(scenario_dir / "experiment.yaml")

    assert document["apiVersion"] == CHAOS_API_VERSION
    assert document["kind"] in EXPERIMENT_KINDS
    assert document["metadata"]["namespace"] == CHAOS_NAMESPACE


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_experiment_selects_pods_of_the_demo_app_by_label_only(scenario_dir: Path) -> None:
    (document,) = load_documents(scenario_dir / "experiment.yaml")
    labels = [
        deployment["spec"]["template"]["metadata"]["labels"]
        for deployment in deployments().values()
    ]

    found = selectors(document["spec"])
    assert found
    for selector in found:
        # Without namespaces, Chaos Mesh selects pods in the namespace of the experiment.
        assert set(selector) == {"labelSelectors"}
        assert any(selector["labelSelectors"].items() <= item.items() for item in labels)
    assert not ESCAPING_FIELDS & set(yaml.safe_dump(document["spec"]).split())


def strings(value: Any) -> set[str]:
    """Return every key and every string value in a nested structure."""
    if isinstance(value, dict):
        return {str(key) for key in value} | {s for item in value.values() for s in strings(item)}
    if isinstance(value, list):
        return {s for item in value for s in strings(item)}
    return {value} if isinstance(value, str) else set()


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_experiment_never_names_a_protected_namespace(scenario_dir: Path) -> None:
    (document,) = load_documents(scenario_dir / "experiment.yaml")

    assert not strings(document) & set(PROTECTED_NAMESPACES)


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_experiment_has_a_fixed_duration(scenario_dir: Path) -> None:
    (document,) = load_documents(scenario_dir / "experiment.yaml")

    if document["kind"] == "Workflow":
        for template in document["spec"]["templates"]:
            assert 0 < seconds(template["deadline"]) <= MAX_DURATION_SECONDS
    else:
        assert 0 < seconds(document["spec"]["duration"]) <= MAX_DURATION_SECONDS


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_stress_stays_within_the_memory_limit_of_its_container(scenario_dir: Path) -> None:
    (document,) = load_documents(scenario_dir / "experiment.yaml")

    for kind, spec in chaos_specs(document):
        if kind != "StressChaos":
            continue
        stressors = spec["stressors"]
        # Only a small memory stressor, no CPU load and no raw stress-ng arguments.
        assert set(stressors) == {"memory"}
        assert "stressngStressors" not in spec
        memory = stressors["memory"]
        assert memory["workers"] == 1
        assert "options" not in memory
        size = _SIZE.match(memory["size"])
        assert size, memory["size"]
        stress_bytes = int(size[1]) * 1024 * 1024
        assert stress_bytes <= MAX_STRESS_BYTES
        # The stressor runs in the memory cgroup of its container, so the memory limit of
        # the container caps what it can take from the machine.
        (target,) = spec["containerNames"]
        limit = _SIZE.match(container(target)["resources"]["limits"]["memory"])
        assert limit
        assert int(limit[1]) * 1024 * 1024 < stress_bytes


# the Chaos Mesh installation


def test_chaos_mesh_uses_containerd_and_the_namespace_filter() -> None:
    values = load_yaml(CHAOS_MESH_VALUES)

    assert values["chaosDaemon"]["runtime"] == "containerd"
    assert values["chaosDaemon"]["socketPath"] == "/run/containerd/containerd.sock"
    assert values["controllerManager"]["enableFilterNamespace"] is True
    assert values["dashboard"]["create"] is False
    assert values["dnsServer"]["create"] is False


def test_chaos_mesh_chart_is_pinned_and_protects_the_system_namespaces() -> None:
    lib = LIB.read_text(encoding="utf-8")

    assert re.search(r'^CHAOS_MESH_CHART_VERSION="\d+\.\d+\.\d+"$', lib, re.M)
    (protected,) = re.findall(r'^CHAOS_PROTECTED_NAMESPACES="([^"]*)"$', lib, re.M)
    assert set(protected.split()) == set(PROTECTED_NAMESPACES)
    assert 'CHAOS_INJECT_ANNOTATION="chaos-mesh.org/inject"' in lib
