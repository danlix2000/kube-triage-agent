"""The failure scenarios of the evaluation and their expected results.

A manifest scenario is a folder of the scenarios directory with a manifest.yaml, which
holds the objects that break, and an expected.yaml with the alert and the result that a
correct report has. A chaos scenario is a folder of the chaos subdirectory with an
experiment.yaml, which holds a Chaos Mesh experiment, and an expected.yaml. Every chaos
scenario breaks the same healthy demo app of chaos/demo-app.yaml while it runs.

The evaluation applies each scenario in a namespace of its own, so the namespace of every
object is replaced. The selectors of an experiment must not name a namespace, so that
Chaos Mesh selects only pods in the namespace of the experiment.
"""

import copy
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from kube_triage_agent.agent.models import RootCauseCategory

DEFAULT_SCENARIOS_DIR = Path("scenarios")
NAMESPACE_PREFIX = "eval-"
MANIFEST_FILE = "manifest.yaml"
EXPECTED_FILE = "expected.yaml"
CHAOS_DIR = "chaos"
DEMO_APP_FILE = "demo-app.yaml"
EXPERIMENT_FILE = "experiment.yaml"
CHAOS_API_VERSION = "chaos-mesh.org/v1alpha1"
# The Chaos Mesh experiments that a chaos scenario may use. Each one injects faults into
# the pods that its selectors choose. Kinds that act on nodes, the kernel, or cloud
# resources are left out.
EXPERIMENT_KINDS = frozenset({"NetworkChaos", "PodChaos", "StressChaos", "Workflow"})
# Fields that would select pods in another namespace or in another cluster.
ESCAPING_FIELDS = frozenset({"namespaces", "pods", "remoteCluster"})
# With the values of make chaos-install, Chaos Mesh injects faults only into the pods of
# namespaces with this annotation set to enabled.
CHAOS_INJECT_ANNOTATION = "chaos-mesh.org/inject"
# A namespace name is a DNS label of at most 63 characters.
_DNS_LABEL = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
_MAX_NAMESPACE_LENGTH = 63


class ScenarioError(ValueError):
    """A scenario does not exist or its files are invalid."""


class ExpectedResult(BaseModel):
    """The fields of expected.yaml that the evaluation uses."""

    model_config = ConfigDict(extra="ignore")

    scenario: str
    workload: str = Field(min_length=1)
    alert: str = Field(min_length=1)
    acceptable_categories: list[RootCauseCategory] = Field(min_length=1)
    key_facts: list[str] = Field(min_length=1)
    alert_labels: dict[str, str] = {}


@dataclass(frozen=True)
class Scenario:
    """A scenario with its expected result and the objects that it applies.

    For a chaos scenario, documents holds the demo app and experiment the Chaos Mesh
    experiment that breaks it. A manifest scenario has no experiment.
    """

    name: str
    workload: str
    alert: str
    acceptable_categories: tuple[RootCauseCategory, ...]
    key_facts: tuple[str, ...]
    # Labels of the alert that name an object other than a pod, such as job_name.
    alert_labels: Mapping[str, str] = field(default_factory=dict)
    documents: tuple[Mapping[str, Any], ...] = ()
    experiment: tuple[Mapping[str, Any], ...] = ()

    @property
    def namespace(self) -> str:
        """The namespace that the evaluation applies the scenario in."""
        return f"{NAMESPACE_PREFIX}{self.name}"

    @property
    def chaos(self) -> bool:
        """Whether a Chaos Mesh experiment breaks the scenario while it runs."""
        return bool(self.experiment)

    @property
    def namespace_annotations(self) -> dict[str, str]:
        """The annotations of the namespace, which allow Chaos Mesh in for a chaos scenario."""
        return {CHAOS_INJECT_ANNOTATION: "enabled"} if self.chaos else {}

    def describe_experiment(self) -> str:
        """Name the experiment, such as NetworkChaos backend-partition."""
        return ", ".join(
            f"{document.get('kind')} {document['metadata'].get('name')}"
            for document in self.experiment
        )


def _scenario_folders(directory: Path) -> dict[str, Path]:
    """Return the folder of each scenario: the manifest scenarios, then the chaos scenarios."""
    if not directory.is_dir():
        raise ScenarioError(
            f"The scenarios directory {directory} does not exist. Run the command from the "
            "repository root, or pass --scenarios-dir."
        )
    folders = {
        path.name: path
        for path in sorted(directory.iterdir())
        if path.name != CHAOS_DIR and (path / EXPECTED_FILE).is_file()
    }
    chaos = directory / CHAOS_DIR
    if chaos.is_dir():
        for path in sorted(chaos.iterdir()):
            if not (path / EXPECTED_FILE).is_file():
                continue
            if path.name in folders:
                raise ScenarioError(
                    f"The chaos scenario {path.name} has the name of the scenario in "
                    f"{folders[path.name]}. Scenario names must be unique."
                )
            folders[path.name] = path
    return folders


def available_scenarios(directory: Path) -> list[str]:
    """Return the names of the manifest scenarios and then of the chaos scenarios, sorted."""
    return list(_scenario_folders(directory))


def load_scenarios(directory: Path, names: Sequence[str] = ()) -> list[Scenario]:
    """Load the named scenarios in the given order, or every scenario when names is empty."""
    folders = _scenario_folders(directory)
    available = list(folders)
    selected = list(dict.fromkeys(names)) or available
    unknown = [name for name in selected if name not in available]
    if unknown:
        raise ScenarioError(
            f"Unknown scenario: {', '.join(unknown)}. Available: {', '.join(available)}."
        )
    if not selected:
        raise ScenarioError(f"The directory {directory} contains no scenarios.")
    return [load_scenario(folders[name]) for name in selected]


def _read_yaml(path: Path) -> list[Any]:
    try:
        with path.open(encoding="utf-8") as stream:
            return [document for document in yaml.safe_load_all(stream) if document]
    except (OSError, yaml.YAMLError) as error:
        raise ScenarioError(f"Could not read {path}: {error}") from error


def _read_expected(folder: Path) -> ExpectedResult:
    name = folder.name
    namespace = f"{NAMESPACE_PREFIX}{name}"
    if not _DNS_LABEL.match(name) or len(namespace) > _MAX_NAMESPACE_LENGTH:
        raise ScenarioError(
            f"The scenario name {name} does not give a valid namespace name {namespace}."
        )
    expected_documents = _read_yaml(folder / EXPECTED_FILE)
    if len(expected_documents) != 1:
        raise ScenarioError(f"{folder / EXPECTED_FILE} must hold one YAML document.")
    try:
        expected = ExpectedResult.model_validate(expected_documents[0])
    except ValidationError as error:
        raise ScenarioError(f"{folder / EXPECTED_FILE} is invalid: {error}") from error
    if expected.scenario != name:
        raise ScenarioError(
            f"{folder / EXPECTED_FILE} names the scenario {expected.scenario}, not {name}."
        )
    return expected


def _require_namespaces(documents: list[Any], path: Path) -> None:
    if not documents:
        raise ScenarioError(f"{path} holds no objects.")
    for document in documents:
        metadata = document.get("metadata") if isinstance(document, dict) else None
        if not isinstance(metadata, dict) or not metadata.get("namespace"):
            # Deleting the namespace of the scenario must remove everything it created.
            raise ScenarioError(
                f"Every object in {path} must set metadata.namespace. "
                "Objects without a namespace are not supported."
            )


def _keys(value: Any) -> Iterator[str]:
    """Yield every mapping key in a nested structure of mappings and lists."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _keys(item)


def _check_experiment(document: Mapping[str, Any], path: Path) -> None:
    """Accept only experiments that stay in the namespace of the scenario."""
    kind = document.get("kind")
    if document.get("apiVersion") != CHAOS_API_VERSION or kind not in EXPERIMENT_KINDS:
        raise ScenarioError(
            f"{path} holds {kind or 'an object without a kind'}. An experiment must be one of "
            f"{', '.join(sorted(EXPERIMENT_KINDS))} with apiVersion {CHAOS_API_VERSION}."
        )
    escaping = sorted(ESCAPING_FIELDS.intersection(_keys(document.get("spec"))))
    if escaping:
        raise ScenarioError(
            f"{path} sets {', '.join(escaping)}, which could select pods outside the namespace "
            "of the scenario. Select pods with labelSelectors, and leave out namespaces, so "
            "that Chaos Mesh selects pods in the namespace of the experiment only."
        )


def load_scenario(folder: Path) -> Scenario:
    """Load one scenario folder and check that it can run in a namespace of its own."""
    expected = _read_expected(folder)
    if folder.parent.name == CHAOS_DIR:
        app_file = folder.parent / DEMO_APP_FILE
        # The evaluation creates the namespace itself, so a Namespace object of the demo
        # app is left out.
        documents = [
            document
            for document in _read_yaml(app_file)
            if not (isinstance(document, dict) and document.get("kind") == "Namespace")
        ]
        _require_namespaces(documents, app_file)
        experiment = _read_yaml(folder / EXPERIMENT_FILE)
        _require_namespaces(experiment, folder / EXPERIMENT_FILE)
        for document in experiment:
            _check_experiment(document, folder / EXPERIMENT_FILE)
    else:
        documents = _read_yaml(folder / MANIFEST_FILE)
        _require_namespaces(documents, folder / MANIFEST_FILE)
        experiment = []

    return Scenario(
        name=folder.name,
        workload=expected.workload,
        alert=expected.alert,
        acceptable_categories=tuple(expected.acceptable_categories),
        key_facts=tuple(expected.key_facts),
        alert_labels=dict(expected.alert_labels),
        documents=tuple(documents),
        experiment=tuple(experiment),
    )


def _render(documents: Sequence[Mapping[str, Any]], namespace: str) -> str:
    moved = [copy.deepcopy(dict(document)) for document in documents]
    for document in moved:
        document["metadata"]["namespace"] = namespace
    return yaml.safe_dump_all(moved, sort_keys=False)


def render_manifest(scenario: Scenario, namespace: str) -> str:
    """Return the objects of the scenario, or its demo app, with every object in the namespace."""
    return _render(scenario.documents, namespace)


def render_experiment(scenario: Scenario, namespace: str) -> str:
    """Return the experiment of a chaos scenario with every object in the namespace."""
    return _render(scenario.experiment, namespace)
