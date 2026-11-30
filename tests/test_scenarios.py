"""Consistency checks for the failure scenarios in scenarios/."""

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = REPO_ROOT / "scenarios"
ALERT_RULES = REPO_ROOT / "deploy" / "monitoring" / "alert-rules.yaml"
DEMO_NAMESPACE = "demo"
REQUIRED_FILES = ("manifest.yaml", "README.md", "expected.yaml")
SCENARIO_DIRS = sorted(path for path in SCENARIOS_DIR.iterdir() if path.is_dir())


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
def test_manifest_deploys_expected_workload_into_demo_namespace(scenario_dir: Path) -> None:
    expected = load_yaml(scenario_dir / "expected.yaml")
    documents = load_manifest(scenario_dir)
    deployments = {doc["metadata"]["name"] for doc in documents if doc["kind"] == "Deployment"}

    assert all(doc["metadata"]["namespace"] == DEMO_NAMESPACE for doc in documents)
    assert expected["workload"] in deployments


@pytest.mark.parametrize("scenario_dir", SCENARIO_DIRS, ids=lambda path: path.name)
def test_containers_set_resource_requests_and_memory_limits(scenario_dir: Path) -> None:
    for doc in load_manifest(scenario_dir):
        if doc["kind"] != "Deployment":
            continue
        for container in doc["spec"]["template"]["spec"]["containers"]:
            resources = container["resources"]
            assert {"cpu", "memory"} <= resources["requests"].keys(), container["name"]
            assert "memory" in resources["limits"], container["name"]
