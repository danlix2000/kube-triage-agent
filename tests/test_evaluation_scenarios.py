"""Tests for loading the scenarios of the evaluation and moving them to their namespace."""

from pathlib import Path

import pytest
import yaml

from kube_triage_agent.agent.models import RootCauseCategory
from kube_triage_agent.evaluation import ScenarioError, failure_signal, load_scenarios
from kube_triage_agent.evaluation.scenarios import render_experiment, render_manifest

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
    manifest = sorted(
        path.name for path in SCENARIOS_DIR.iterdir() if (path / "manifest.yaml").is_file()
    )
    chaos = sorted(path.name for path in (SCENARIOS_DIR / "chaos").iterdir() if path.is_dir())

    assert [scenario.name for scenario in scenarios] == manifest + chaos
    assert [scenario.name for scenario in scenarios if scenario.chaos] == chaos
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


# chaos scenarios

DEMO_APP = """\
apiVersion: v1
kind: Namespace
metadata:
  name: chaos-demo
  annotations:
    chaos-mesh.org/inject: enabled
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
  namespace: chaos-demo
"""
EXPERIMENT = """\
apiVersion: chaos-mesh.org/v1alpha1
kind: PodChaos
metadata:
  name: kill-web
  namespace: chaos-demo
spec:
  action: container-kill
  mode: all
  containerNames: ["web"]
  selector:
    labelSelectors:
      app.kubernetes.io/name: web
"""


def write_chaos_scenario(
    directory: Path, name: str = "kill-web", experiment: str = EXPERIMENT
) -> Path:
    chaos = directory / "chaos"
    chaos.mkdir(parents=True, exist_ok=True)
    (chaos / "demo-app.yaml").write_text(DEMO_APP, encoding="utf-8")
    folder = chaos / name
    folder.mkdir()
    (folder / "expected.yaml").write_text(EXPECTED.format(name=name), encoding="utf-8")
    (folder / "experiment.yaml").write_text(experiment, encoding="utf-8")
    return folder


def test_chaos_scenarios_follow_the_manifest_scenarios() -> None:
    names = [scenario.name for scenario in load_scenarios(SCENARIOS_DIR)]

    assert names.index("readiness-failure") < names.index("backend-partition")
    assert "chaos" not in names
    assert "demo-app" not in names


def test_a_chaos_scenario_holds_the_demo_app_and_the_experiment() -> None:
    (scenario,) = load_scenarios(SCENARIOS_DIR, ["backend-partition"])

    assert scenario.chaos
    assert scenario.workload == "frontend"
    assert scenario.namespace == "eval-backend-partition"
    assert scenario.namespace_annotations == {"chaos-mesh.org/inject": "enabled"}
    # The evaluation creates the namespace itself, so the Namespace of the demo app is left out.
    kinds = [document["kind"] for document in scenario.documents]
    assert "Namespace" not in kinds
    assert kinds.count("Deployment") == 2
    assert scenario.describe_experiment() == "NetworkChaos backend-partition"


def test_a_manifest_scenario_has_no_experiment() -> None:
    (scenario,) = load_scenarios(SCENARIOS_DIR, ["crashloop"])

    assert not scenario.chaos
    assert scenario.experiment == ()
    assert scenario.namespace_annotations == {}


def test_render_experiment_moves_the_experiment_to_the_namespace() -> None:
    (scenario,) = load_scenarios(SCENARIOS_DIR, ["container-kill"])

    (document,) = yaml.safe_load_all(render_experiment(scenario, "eval-container-kill"))
    app = list(yaml.safe_load_all(render_manifest(scenario, "eval-container-kill")))

    assert document["kind"] == "Workflow"
    assert document["metadata"]["namespace"] == "eval-container-kill"
    assert {item["metadata"]["namespace"] for item in app} == {"eval-container-kill"}


@pytest.mark.parametrize(
    ("change", "field"),
    [
        (
            ("    labelSelectors:", "    namespaces: [kube-system]\n    labelSelectors:"),
            "namespaces",
        ),
        (
            (
                "    labelSelectors:",
                "    pods:\n      monitoring: [prometheus-0]\n    labelSelectors:",
            ),
            "pods",
        ),
        (("  mode: all", "  mode: all\n  remoteCluster: production"), "remoteCluster"),
    ],
)
def test_an_experiment_that_could_leave_its_namespace_is_rejected(
    tmp_path: Path, change: tuple[str, str], field: str
) -> None:
    write_chaos_scenario(tmp_path, experiment=EXPERIMENT.replace(*change))

    with pytest.raises(ScenarioError, match=rf"sets {field}, which could select pods outside"):
        load_scenarios(tmp_path)


@pytest.mark.parametrize(
    "experiment",
    [
        EXPERIMENT.replace("kind: PodChaos", "kind: KernelChaos"),
        EXPERIMENT.replace("chaos-mesh.org/v1alpha1", "apps/v1").replace(
            "kind: PodChaos", "kind: Deployment"
        ),
    ],
)
def test_an_object_other_than_a_supported_experiment_is_rejected(
    tmp_path: Path, experiment: str
) -> None:
    write_chaos_scenario(tmp_path, experiment=experiment)

    with pytest.raises(ScenarioError, match="An experiment must be one of NetworkChaos"):
        load_scenarios(tmp_path)


def test_an_experiment_without_namespace_is_rejected(tmp_path: Path) -> None:
    write_chaos_scenario(tmp_path, experiment=EXPERIMENT.replace("  namespace: chaos-demo\n", ""))

    with pytest.raises(ScenarioError, match=r"experiment\.yaml must set metadata\.namespace"):
        load_scenarios(tmp_path)


def test_a_chaos_scenario_needs_the_demo_app(tmp_path: Path) -> None:
    write_chaos_scenario(tmp_path)
    (tmp_path / "chaos" / "demo-app.yaml").unlink()

    with pytest.raises(ScenarioError, match=r"Could not read .*demo-app\.yaml"):
        load_scenarios(tmp_path)


def test_a_chaos_scenario_needs_a_unique_name(tmp_path: Path) -> None:
    write_scenario(tmp_path, name="web")
    write_chaos_scenario(tmp_path, name="web")

    with pytest.raises(ScenarioError, match="Scenario names must be unique"):
        load_scenarios(tmp_path)


def test_a_chaos_scenario_is_loaded_from_another_directory(tmp_path: Path) -> None:
    write_scenario(tmp_path, name="web")
    write_chaos_scenario(tmp_path)

    scenarios = load_scenarios(tmp_path)

    assert [(scenario.name, scenario.chaos) for scenario in scenarios] == [
        ("web", False),
        ("kill-web", True),
    ]
