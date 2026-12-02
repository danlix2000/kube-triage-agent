"""Applying the scenarios of the evaluation and deleting them again, with kubectl.

The agent itself never changes the cluster. Only the evaluation harness does, through
kubectl and the credentials of the person who runs it, and only in namespaces that it
creates and labels as its own.
"""

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from kubernetes import config
from kubernetes.config.config_exception import ConfigException

MANAGED_BY_LABEL = "app.kubernetes.io/managed-by"
MANAGED_BY_VALUE = "kube-triage-eval"
COMMAND_TIMEOUT_SECONDS = 120.0
DELETE_TIMEOUT_SECONDS = 300

Runner = Callable[..., subprocess.CompletedProcess[str]]


class ClusterError(RuntimeError):
    """A scenario could not be applied or deleted."""


class NamespaceInUseError(ClusterError):
    """The namespace of a scenario exists and the evaluation did not create it."""


class ScenarioCluster(Protocol):
    """Creates the namespace of a scenario, applies its objects, and deletes it again."""

    def prepare(self, namespace: str) -> None:
        """Remove what an interrupted evaluation left in the namespace.

        Raises NamespaceInUseError, without any change, when the namespace exists and the
        evaluation did not create it.
        """

    def apply(
        self, namespace: str, manifest: str, *, annotations: Mapping[str, str] | None = None
    ) -> None:
        """Create the namespace with the label of the evaluation and apply the manifest.

        The namespace also gets the given annotations, such as the one that allows Chaos
        Mesh to inject faults into its pods.
        """

    def check(self, namespace: str, manifest: str) -> None:
        """Ask the API server whether it accepts the manifest, without changing anything."""

    def remove(self, namespace: str, manifest: str) -> None:
        """Delete the objects of the manifest and wait until they and their dependents are gone."""

    def teardown(self, namespace: str) -> None:
        """Delete the namespace, if the evaluation created it, and wait until it is gone."""


def kube_context(context: str | None) -> str:
    """Return the given kubeconfig context, or the current context of the kubeconfig."""
    if context:
        return context
    try:
        _, active = config.list_kube_config_contexts()
    except (ConfigException, OSError) as error:
        raise ClusterError(f"Could not read the current kubeconfig context: {error}") from error
    return str(active["name"])


class Kubectl:
    """A ScenarioCluster that runs kubectl with one kubeconfig context."""

    def __init__(
        self, context: str, *, executable: str = "kubectl", runner: Runner = subprocess.run
    ) -> None:
        self.context = context
        self.executable = executable
        self.runner = runner

    def _run(
        self,
        arguments: Sequence[str],
        *,
        stdin: str | None = None,
        timeout: float = COMMAND_TIMEOUT_SECONDS,
    ) -> str:
        command = [self.executable, "--context", self.context, *arguments]
        shown = " ".join(["kubectl", *arguments])
        try:
            result = self.runner(
                command,
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise ClusterError(
                f"{self.executable} was not found. Install kubectl as docs/prerequisites.md shows."
            ) from error
        except subprocess.TimeoutExpired as error:
            raise ClusterError(f"{shown} did not finish within {timeout:g} seconds.") from error
        if result.returncode != 0:
            output = (result.stderr or result.stdout or "").strip()
            raise ClusterError(f"{shown} failed with exit code {result.returncode}: {output}")
        return result.stdout or ""

    def _labels(self, namespace: str) -> dict[str, Any] | None:
        """Return the labels of the namespace, or None when it does not exist."""
        output = self._run(["get", "namespace", namespace, "--ignore-not-found", "--output=json"])
        if not output.strip():
            return None
        try:
            metadata = json.loads(output).get("metadata") or {}
        except (ValueError, AttributeError) as error:
            raise ClusterError(f"kubectl returned an unexpected namespace: {error}") from error
        return dict(metadata.get("labels") or {})

    def prepare(self, namespace: str) -> None:
        labels = self._labels(namespace)
        if labels is None:
            return
        if labels.get(MANAGED_BY_LABEL) != MANAGED_BY_VALUE:
            raise NamespaceInUseError(
                f"The namespace {namespace} exists and kube-triage eval did not create it, so "
                "the evaluation leaves it as it is and skips the scenario."
            )
        self.teardown(namespace)

    def apply(
        self, namespace: str, manifest: str, *, annotations: Mapping[str, str] | None = None
    ) -> None:
        metadata: dict[str, Any] = {
            "name": namespace,
            "labels": {MANAGED_BY_LABEL: MANAGED_BY_VALUE},
        }
        if annotations:
            metadata["annotations"] = dict(annotations)
        namespace_object = {"apiVersion": "v1", "kind": "Namespace", "metadata": metadata}
        self._run(["apply", "--filename=-"], stdin=json.dumps(namespace_object))
        self._run(["apply", f"--namespace={namespace}", "--filename=-"], stdin=manifest)

    def check(self, namespace: str, manifest: str) -> None:
        self._run(
            ["apply", f"--namespace={namespace}", "--dry-run=server", "--filename=-"],
            stdin=manifest,
        )

    def remove(self, namespace: str, manifest: str) -> None:
        # Foreground deletion waits for the objects that an experiment created, such as the
        # Schedule and the PodChaos objects of a Workflow, while Chaos Mesh removes the
        # faults that they injected.
        self._run(
            [
                "delete",
                f"--namespace={namespace}",
                "--filename=-",
                "--ignore-not-found",
                "--cascade=foreground",
                "--wait=true",
                f"--timeout={DELETE_TIMEOUT_SECONDS}s",
            ],
            stdin=manifest,
            timeout=DELETE_TIMEOUT_SECONDS + COMMAND_TIMEOUT_SECONDS,
        )

    def teardown(self, namespace: str) -> None:
        # The label selector makes sure that only a namespace of the evaluation is deleted.
        self._run(
            [
                "delete",
                "namespace",
                f"--selector={MANAGED_BY_LABEL}={MANAGED_BY_VALUE}",
                f"--field-selector=metadata.name={namespace}",
                "--wait=true",
                f"--timeout={DELETE_TIMEOUT_SECONDS}s",
            ],
            timeout=DELETE_TIMEOUT_SECONDS + COMMAND_TIMEOUT_SECONDS,
        )
