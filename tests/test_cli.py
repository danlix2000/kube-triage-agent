"""Tests for the kube-triage command line interface."""

from typing import Any

import pytest
from typer.testing import CliRunner

from kube_triage_agent import __version__, cli
from kube_triage_agent.cli import app
from kube_triage_agent.config import Settings
from kube_triage_agent.evidence import EvidenceItem
from kube_triage_agent.k8s import KubeConfigError
from kube_triage_agent.k8s.models import PodLogs
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import make_clients


@pytest.mark.parametrize("args", [["--version"], ["version"]])
def test_cli_prints_version(args: list[str]) -> None:
    result = CliRunner().invoke(app, args)

    assert result.exit_code == 0
    assert result.output.strip() == f"kube-triage {__version__}"


def test_inspect_prints_redacted_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    clients, _, _ = make_clients()
    seen: dict[str, Any] = {}

    def fake_load_clients(settings: Settings) -> Any:
        seen["settings"] = settings
        return clients

    def fake_gather(*args: Any, **kwargs: Any) -> list[EvidenceItem]:
        seen["args"] = args
        seen["kwargs"] = kwargs
        return [
            EvidenceItem(
                "Logs of container app",
                PodLogs(
                    namespace="demo",
                    pod="web-1",
                    container="app",
                    previous=False,
                    tail_lines=50,
                    line_count=1,
                    truncated=False,
                    text="connecting with DB_PASSWORD=hunter2",
                ),
            ),
            EvidenceItem(
                "Owner workload",
                ToolError(error=ErrorKind.NOT_FOUND, message="ReplicaSet demo/web was not found."),
            ),
        ]

    monkeypatch.setattr(cli, "load_clients", fake_load_clients)
    monkeypatch.setattr(cli, "gather_pod_evidence", fake_gather)

    result = CliRunner().invoke(
        app,
        [
            "inspect",
            "--namespace",
            "demo",
            "--pod",
            "web-1",
            "--tail-lines",
            "50",
            "--context",
            "kind-kube-triage",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "== Logs of container app ==" in result.output
    assert "DB_PASSWORD=[REDACTED]" in result.output
    assert "hunter2" not in result.output
    assert "== Owner workload ==" in result.output
    assert '"error": "not_found"' in result.output
    assert seen["settings"].kube_context == "kind-kube-triage"
    assert seen["args"][1:] == ("demo", "web-1")
    assert seen["kwargs"]["tail_lines"] == 50
    assert seen["kwargs"]["prometheus"] is None


def test_inspect_reports_missing_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(settings: Settings) -> Any:
        raise KubeConfigError("Could not load kubeconfig credentials: no configuration found")

    monkeypatch.setattr(cli, "load_clients", fail)

    result = CliRunner().invoke(app, ["inspect", "--namespace", "demo", "--pod", "web-1"])

    assert result.exit_code == 1
    assert "Could not load kubeconfig credentials" in result.output


def test_inspect_rejects_invalid_prometheus_url() -> None:
    result = CliRunner().invoke(
        app,
        ["inspect", "-n", "demo", "-p", "web-1", "--prometheus-url", "localhost:9090"],
    )

    assert result.exit_code == 2
    assert "Invalid configuration" in result.output


def test_inspect_requires_namespace_and_pod() -> None:
    result = CliRunner().invoke(app, ["inspect", "--pod", "web-1"])

    assert result.exit_code != 0
