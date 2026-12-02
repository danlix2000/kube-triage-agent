"""The failure scenarios of the evaluation and their expected results.

Each folder of the scenarios directory holds a manifest.yaml with the objects that break,
and an expected.yaml with the alert and the result that a correct report has. The
evaluation applies each scenario in a namespace of its own, so the namespace of every
object in the manifest is replaced.
"""

import copy
import re
from collections.abc import Mapping, Sequence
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
    """A scenario with its expected result and the objects of its manifest."""

    name: str
    workload: str
    alert: str
    acceptable_categories: tuple[RootCauseCategory, ...]
    key_facts: tuple[str, ...]
    # Labels of the alert that name an object other than a pod, such as job_name.
    alert_labels: Mapping[str, str] = field(default_factory=dict)
    documents: tuple[Mapping[str, Any], ...] = ()

    @property
    def namespace(self) -> str:
        """The namespace that the evaluation applies the scenario in."""
        return f"{NAMESPACE_PREFIX}{self.name}"


def available_scenarios(directory: Path) -> list[str]:
    """Return the names of the scenario folders, sorted."""
    if not directory.is_dir():
        raise ScenarioError(
            f"The scenarios directory {directory} does not exist. Run the command from the "
            "repository root, or pass --scenarios-dir."
        )
    return sorted(path.name for path in directory.iterdir() if (path / EXPECTED_FILE).is_file())


def load_scenarios(directory: Path, names: Sequence[str] = ()) -> list[Scenario]:
    """Load the named scenarios in the given order, or every scenario when names is empty."""
    available = available_scenarios(directory)
    selected = list(dict.fromkeys(names)) or available
    unknown = [name for name in selected if name not in available]
    if unknown:
        raise ScenarioError(
            f"Unknown scenario: {', '.join(unknown)}. Available: {', '.join(available)}."
        )
    if not selected:
        raise ScenarioError(f"The directory {directory} contains no scenarios.")
    return [load_scenario(directory / name) for name in selected]


def _read_yaml(path: Path) -> list[Any]:
    try:
        with path.open(encoding="utf-8") as stream:
            return [document for document in yaml.safe_load_all(stream) if document]
    except (OSError, yaml.YAMLError) as error:
        raise ScenarioError(f"Could not read {path}: {error}") from error


def load_scenario(folder: Path) -> Scenario:
    """Load one scenario folder and check that it can run in a namespace of its own."""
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

    documents = _read_yaml(folder / MANIFEST_FILE)
    if not documents:
        raise ScenarioError(f"{folder / MANIFEST_FILE} holds no objects.")
    for document in documents:
        metadata = document.get("metadata") if isinstance(document, dict) else None
        if not isinstance(metadata, dict) or not metadata.get("namespace"):
            # Deleting the namespace of the scenario must remove everything it created.
            raise ScenarioError(
                f"Every object in {folder / MANIFEST_FILE} must set metadata.namespace. "
                "Objects without a namespace are not supported."
            )

    return Scenario(
        name=name,
        workload=expected.workload,
        alert=expected.alert,
        acceptable_categories=tuple(expected.acceptable_categories),
        key_facts=tuple(expected.key_facts),
        alert_labels=dict(expected.alert_labels),
        documents=tuple(documents),
    )


def render_manifest(scenario: Scenario, namespace: str) -> str:
    """Return the manifest of the scenario with every object in the given namespace."""
    documents = [copy.deepcopy(dict(document)) for document in scenario.documents]
    for document in documents:
        document["metadata"]["namespace"] = namespace
    return yaml.safe_dump_all(documents, sort_keys=False)
