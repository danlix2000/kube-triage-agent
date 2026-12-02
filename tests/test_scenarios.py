"""Consistency checks for the failure scenarios in scenarios/."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from kube_triage_agent.agent.subject import KNOWN_ALERTS, PLANNED_ALERTS, find_subject

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = REPO_ROOT / "scenarios"
ALERT_RULES = REPO_ROOT / "deploy" / "monitoring" / "alert-rules.yaml"
DEMO_NAMESPACE = "demo"
REQUIRED_FILES = ("manifest.yaml", "README.md", "expected.yaml")
WORKLOAD_KINDS = frozenset({"Deployment", "StatefulSet", "DaemonSet", "Job"})
# The chaos scenarios have their own layout and tests in test_chaos_scenarios.py.
SCENARIO_DIRS = sorted(
    path for path in SCENARIOS_DIR.iterdir() if path.is_dir() and path.name != "chaos"
)


def load_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def load_manifest(scenario_dir: Path) -> list[dict[str, Any]]:
    with (scenario_dir / "manifest.yaml").open(encoding="utf-8") as stream:
        return [document for document in yaml.safe_load_all(stream) if document]


def category_names() -> set[str]:
    categories = load_yaml(SCENARIOS_DIR / "categories.yaml")["categories"]
    return {category["name"] for category in categories}


def alert_names() -> set[str]:
    groups = load_yaml(ALERT_RULES)["spec"]["groups"]
    return {rule["alert"] for group in groups for rule in group["rules"] if "alert" in rule}


def test_categories_are_unique_and_described() -> None:
    categories = load_yaml(SCENARIOS_DIR / "categories.yaml")["categories"]
    names = [category["name"] for category in categories]

    assert len(names) == len(set(names))
    assert "unknown" in names
    assert all(category.get("description") for category in categories)


def test_scenarios_exist() -> None:
    assert SCENARIO_DIRS


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_scenario_has_required_files(scenario_dir: Path) -> None:
    for name in REQUIRED_FILES:
        assert (scenario_dir / name).is_file(), f"{scenario_dir.name} is missing {name}"


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_expected_result_references_known_names(scenario_dir: Path) -> None:
    expected = load_yaml(scenario_dir / "expected.yaml")
    alerts = alert_names()

    assert expected["scenario"] == scenario_dir.name
    assert expected["namespace"] == DEMO_NAMESPACE
    assert expected["root_cause_category"] in category_names()
    assert expected["alert"] in alerts
    assert set(expected["related_alerts"]) <= alerts
    assert expected["alert"] not in expected["related_alerts"]


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_expected_result_lists_acceptable_categories_and_key_facts(scenario_dir: Path) -> None:
    expected = load_yaml(scenario_dir / "expected.yaml")
    acceptable = expected["acceptable_categories"]
    facts = expected["key_facts"]

    assert expected["root_cause_category"] in acceptable
    assert len(acceptable) == len(set(acceptable))
    assert set(acceptable) <= category_names() - {"unknown"}
    assert facts
    assert all(isinstance(fact, str) and fact.strip() for fact in facts)


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_alert_labels_name_an_object_of_the_scenario(scenario_dir: Path) -> None:
    # An alert about a pod names a pod of the workload. Any other alert names its object
    # with labels, as its alert rule does, and the scenario creates that object.
    expected = load_yaml(scenario_dir / "expected.yaml")
    labels = expected["alert_labels"]

    if expected["alert"] in KNOWN_ALERTS:
        assert labels == {}
        return
    subject = find_subject(expected["alert"], DEMO_NAMESPACE, None, labels)
    assert subject is not None
    objects = {(doc["kind"], doc["metadata"]["name"]) for doc in load_manifest(scenario_dir)}
    assert (subject.kind, subject.name) in objects


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_key_facts_can_be_observed_in_the_cluster(scenario_dir: Path) -> None:
    # Every key fact appears in the objects that the scenario creates, so the evidence
    # tools can find it and a correct report can name it.
    expected = load_yaml(scenario_dir / "expected.yaml")
    manifest = (scenario_dir / "manifest.yaml").read_text(encoding="utf-8").lower()

    for fact in expected["key_facts"]:
        assert fact.lower() in manifest, fact


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_readme_lists_the_expected_result(scenario_dir: Path) -> None:
    expected = load_yaml(scenario_dir / "expected.yaml")
    readme = (scenario_dir / "README.md").read_text(encoding="utf-8")

    assert f"| Alert | `{expected['alert']}` |" in readme
    assert f"`{expected['root_cause_category']}`" in readme
    facts = ", ".join(f"`{fact}`" for fact in expected["key_facts"])
    assert f"| Key facts | {facts} |" in readme
    assert f"make scenario NAME={scenario_dir.name}" in readme


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_manifest_deploys_expected_workload_into_demo_namespace(scenario_dir: Path) -> None:
    expected = load_yaml(scenario_dir / "expected.yaml")
    documents = load_manifest(scenario_dir)
    workloads = {doc["metadata"]["name"] for doc in documents if doc["kind"] in WORKLOAD_KINDS}

    assert all(doc["metadata"]["namespace"] == DEMO_NAMESPACE for doc in documents)
    assert expected["workload"] in workloads


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_containers_set_resource_requests_and_memory_limits(scenario_dir: Path) -> None:
    workloads = [doc for doc in load_manifest(scenario_dir) if doc["kind"] in WORKLOAD_KINDS]

    assert workloads
    for doc in workloads:
        for container in doc["spec"]["template"]["spec"]["containers"]:
            resources = container["resources"]
            assert {"cpu", "memory"} <= resources["requests"].keys(), container["name"]
            assert "memory" in resources["limits"], container["name"]


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_containers_run_without_root_or_privileges(scenario_dir: Path) -> None:
    for doc in load_manifest(scenario_dir):
        if doc["kind"] not in WORKLOAD_KINDS:
            continue
        pod = doc["spec"]["template"]["spec"]
        assert pod["securityContext"]["runAsNonRoot"] is True, doc["metadata"]["name"]
        for container in pod["containers"]:
            security = container["securityContext"]
            assert security["allowPrivilegeEscalation"] is False, container["name"]
            assert security["capabilities"] == {"drop": ["ALL"]}, container["name"]


def test_demo_alerts_have_an_evidence_plan() -> None:
    assert alert_names() <= PLANNED_ALERTS
