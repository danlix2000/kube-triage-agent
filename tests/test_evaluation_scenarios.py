"""Tests for loading the scenarios of the evaluation and moving them to their namespace."""

from pathlib import Path

import pytest
import yaml

from kube_triage_agent.agent.models import RootCauseCategory
from kube_triage_agent.evaluation import ScenarioError, failure_signal, load_scenarios
from kube_triage_agent.evaluation.scenarios import render_manifest

SCENARIOS_DIR = Path(__file__).resolve().parent.parent / "scenarios"

EXPECTED = """\
scenario: {name}
namespace: demo
workload: web
alert: ContainerCrashLooping
alert_labels: {{}}
root_cause_category: missing_config
acceptable_categories: [missing_config]
key_facts: ["API_URL"]
related_alerts: []
"""
MANIFEST = """\
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  namespace: demo
"""


def write_scenario(
    directory: Path, name: str = "web", expected: str = EXPECTED, manifest: str = MANIFEST
) -> Path:
    folder = directory / name
    folder.mkdir(parents=True)
    (folder / "expected.yaml").write_text(expected.format(name=name), encoding="utf-8")
    (folder / "manifest.yaml").write_text(manifest, encoding="utf-8")
    return folder


def test_every_scenario_of_the_repository_can_be_evaluated() -> None:
    scenarios = load_scenarios(SCENARIOS_DIR)

    assert [scenario.name for scenario in scenarios] == sorted(
        path.name for path in SCENARIOS_DIR.iterdir() if path.is_dir()
    )
    for scenario in scenarios:
        assert scenario.namespace == f"eval-{scenario.name}"
        assert failure_signal(scenario)


def test_load_scenarios_reads_the_expected_result() -> None:
    (scenario,) = load_scenarios(SCENARIOS_DIR, ["no-endpoints"])

    assert scenario.alert == "ServiceWithoutReadyEndpoints"
    assert scenario.workload == "checkout-web"
    assert scenario.acceptable_categories == (
        RootCauseCategory.DEPENDENCY_FAILURE,
        RootCauseCategory.INVALID_CONFIG,
    )
    assert scenario.key_facts == ("pricing-api", "selector")
    assert scenario.alert_labels == {"service": "pricing-api"}


def test_load_scenarios_keeps_the_given_order_without_duplicates() -> None:
    scenarios = load_scenarios(SCENARIOS_DIR, ["job-failure", "crashloop", "job-failure"])

    assert [scenario.name for scenario in scenarios] == ["job-failure", "crashloop"]


def test_load_scenarios_rejects_an_unknown_name() -> None:
    with pytest.raises(ScenarioError, match=r"Unknown scenario: nope\. Available: bad-config"):
        load_scenarios(SCENARIOS_DIR, ["crashloop", "nope"])


def test_load_scenarios_needs_the_directory(tmp_path: Path) -> None:
    with pytest.raises(ScenarioError, match="pass --scenarios-dir"):
        load_scenarios(tmp_path / "missing")


def test_load_scenarios_needs_a_scenario(tmp_path: Path) -> None:
    with pytest.raises(ScenarioError, match="contains no scenarios"):
        load_scenarios(tmp_path)


def test_render_manifest_moves_every_object_to_the_namespace() -> None:
    (scenario,) = load_scenarios(SCENARIOS_DIR, ["no-endpoints"])

    documents = list(yaml.safe_load_all(render_manifest(scenario, "eval-no-endpoints")))

    assert [document["kind"] for document in documents] == ["Service", "Deployment", "Deployment"]
    assert {document["metadata"]["namespace"] for document in documents} == {"eval-no-endpoints"}
    # The loaded scenario itself is unchanged.
    assert {document["metadata"]["namespace"] for document in scenario.documents} == {"demo"}


def test_a_scenario_with_an_object_without_namespace_is_rejected(tmp_path: Path) -> None:
    write_scenario(tmp_path, manifest=MANIFEST + "---\nkind: StorageClass\nmetadata:\n  name: x\n")

    with pytest.raises(ScenarioError, match=r"must set metadata\.namespace"):
        load_scenarios(tmp_path)


@pytest.mark.parametrize(
    ("expected", "message"),
    [
        (EXPECTED.replace('key_facts: ["API_URL"]', "key_facts: []"), "is invalid"),
        (EXPECTED.replace("[missing_config]", "[flaky]"), "is invalid"),
        (EXPECTED.replace("scenario: {name}", "scenario: other"), "names the scenario other"),
        (EXPECTED + "---\nscenario: again\n", "must hold one YAML document"),
        ("scenario: [", "Could not read"),
    ],
)
def test_an_invalid_expected_result_is_rejected(
    tmp_path: Path, expected: str, message: str
) -> None:
    write_scenario(tmp_path, expected=expected)

    with pytest.raises(ScenarioError, match=message):
        load_scenarios(tmp_path)


def test_a_manifest_without_objects_is_rejected(tmp_path: Path) -> None:
    write_scenario(tmp_path, manifest="# nothing\n")

    with pytest.raises(ScenarioError, match="holds no objects"):
        load_scenarios(tmp_path)


def test_a_scenario_name_must_give_a_valid_namespace(tmp_path: Path) -> None:
    write_scenario(tmp_path, name="Web_App")

    with pytest.raises(ScenarioError, match="valid namespace name eval-Web_App"):
        load_scenarios(tmp_path)
