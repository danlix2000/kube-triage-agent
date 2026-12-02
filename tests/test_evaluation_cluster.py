"""Tests for applying and deleting scenarios with kubectl, without running kubectl."""

import json
import subprocess
from typing import Any

import pytest
from kubernetes import config as kube_config
from kubernetes.config.config_exception import ConfigException

from kube_triage_agent.evaluation import ClusterError, Kubectl, NamespaceInUseError, kube_context

OURS = json.dumps(
    {
        "metadata": {
            "name": "eval-crashloop",
            "labels": {"app.kubernetes.io/managed-by": "kube-triage-eval"},
        }
    }
)
FOREIGN = json.dumps({"metadata": {"name": "eval-crashloop", "labels": {"team": "payments"}}})


class FakeRunner:
    """Answers each kubectl command with the next scripted result and records it."""

    def __init__(self, *results: subprocess.CompletedProcess[str] | Exception) -> None:
        self.results = list(results)
        self.commands: list[list[str]] = []
        self.inputs: list[str | None] = []

    def __call__(self, command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert kwargs["capture_output"] is True
        assert kwargs["check"] is False
        assert kwargs["timeout"] > 0
        self.commands.append(command)
        self.inputs.append(kwargs.get("input"))
        result = self.results.pop(0) if self.results else ok()
        if isinstance(result, Exception):
            raise result
        return result


def ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


def failed(stderr: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr=stderr)


def test_apply_creates_the_labeled_namespace_and_applies_the_manifest() -> None:
    runner = FakeRunner()

    Kubectl("kind-kube-triage", runner=runner).apply("eval-crashloop", "kind: Deployment\n")

    assert runner.commands == [
        ["kubectl", "--context", "kind-kube-triage", "apply", "--filename=-"],
        [
            "kubectl",
            "--context",
            "kind-kube-triage",
            "apply",
            "--namespace=eval-crashloop",
            "--filename=-",
        ],
    ]
    namespace = json.loads(runner.inputs[0] or "")
    assert namespace["kind"] == "Namespace"
    assert namespace["metadata"] == {
        "name": "eval-crashloop",
        "labels": {"app.kubernetes.io/managed-by": "kube-triage-eval"},
    }
    assert runner.inputs[1] == "kind: Deployment\n"


def test_apply_annotates_the_namespace_of_a_chaos_scenario() -> None:
    runner = FakeRunner()

    Kubectl("ctx", runner=runner).apply(
        "eval-backend-partition",
        "kind: NetworkChaos\n",
        annotations={"chaos-mesh.org/inject": "enabled"},
    )

    namespace = json.loads(runner.inputs[0] or "")
    assert namespace["metadata"]["annotations"] == {"chaos-mesh.org/inject": "enabled"}
    assert namespace["metadata"]["labels"] == {"app.kubernetes.io/managed-by": "kube-triage-eval"}


def test_check_asks_the_server_without_changing_anything() -> None:
    runner = FakeRunner()

    Kubectl("ctx", runner=runner).check("eval-backend-partition", "kind: NetworkChaos\n")

    assert runner.commands == [
        [
            "kubectl",
            "--context",
            "ctx",
            "apply",
            "--namespace=eval-backend-partition",
            "--dry-run=server",
            "--filename=-",
        ]
    ]
    assert runner.inputs == ["kind: NetworkChaos\n"]


def test_remove_deletes_the_experiment_and_waits_for_its_dependents() -> None:
    runner = FakeRunner()

    Kubectl("ctx", runner=runner).remove("eval-container-kill", "kind: Workflow\n")

    (command,) = runner.commands
    assert command[3:6] == ["delete", "--namespace=eval-container-kill", "--filename=-"]
    assert {"--ignore-not-found", "--cascade=foreground", "--wait=true"} <= set(command)
    assert runner.inputs == ["kind: Workflow\n"]


def test_teardown_deletes_only_a_namespace_of_the_evaluation() -> None:
    runner = FakeRunner()

    Kubectl("ctx", runner=runner).teardown("eval-crashloop")

    (command,) = runner.commands
    assert command[3:6] == [
        "delete",
        "namespace",
        "--selector=app.kubernetes.io/managed-by=kube-triage-eval",
    ]
    assert "--field-selector=metadata.name=eval-crashloop" in command
    assert "--wait=true" in command


def test_prepare_does_nothing_without_the_namespace() -> None:
    runner = FakeRunner(ok(""))

    Kubectl("ctx", runner=runner).prepare("eval-crashloop")

    assert [command[3] for command in runner.commands] == ["get"]


def test_prepare_deletes_what_an_interrupted_evaluation_left() -> None:
    runner = FakeRunner(ok(OURS), ok())

    Kubectl("ctx", runner=runner).prepare("eval-crashloop")

    assert [command[3] for command in runner.commands] == ["get", "delete"]


def test_prepare_leaves_a_namespace_that_the_evaluation_did_not_create() -> None:
    runner = FakeRunner(ok(FOREIGN))

    with pytest.raises(NamespaceInUseError, match="kube-triage eval did not create it"):
        Kubectl("ctx", runner=runner).prepare("eval-crashloop")

    assert [command[3] for command in runner.commands] == ["get"]


def test_an_unexpected_namespace_is_an_error() -> None:
    with pytest.raises(ClusterError, match="unexpected namespace"):
        Kubectl("ctx", runner=FakeRunner(ok("[]"))).prepare("eval-crashloop")


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (failed("error: no context exists"), "kubectl apply --filename=- failed with exit code 1"),
        (FileNotFoundError("kubectl"), "kubectl was not found"),
        (subprocess.TimeoutExpired("kubectl", 120), "did not finish within 120 seconds"),
    ],
)
def test_a_failed_command_is_a_cluster_error(
    result: subprocess.CompletedProcess[str] | Exception, message: str
) -> None:
    with pytest.raises(ClusterError, match=message):
        Kubectl("ctx", runner=FakeRunner(result)).apply("eval-crashloop", "")


def test_kube_context_prefers_the_given_context() -> None:
    assert kube_context("kind-kube-triage") == "kind-kube-triage"


def test_kube_context_reads_the_current_context(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        kube_config,
        "list_kube_config_contexts",
        lambda: ([{"name": "a"}, {"name": "b"}], {"name": "b"}),
    )

    assert kube_context(None) == "b"


def test_kube_context_reports_a_missing_kubeconfig(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> Any:
        raise ConfigException("Invalid kube-config file. No configuration found.")

    monkeypatch.setattr(kube_config, "list_kube_config_contexts", missing)

    with pytest.raises(ClusterError, match="No configuration found"):
        kube_context(None)
