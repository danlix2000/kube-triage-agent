"""Tests for the kube-triage command line interface."""

import json
import os
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient
from kubernetes import client as k8s
from typer.testing import CliRunner

from kube_triage_agent import __version__, cli
from kube_triage_agent.cli import app
from kube_triage_agent.config import Settings
from kube_triage_agent.evidence import EvidenceItem
from kube_triage_agent.k8s import KubeConfigError
from kube_triage_agent.k8s.models import PodLogs
from kube_triage_agent.llm import LLMSettings, create_llm
from kube_triage_agent.prompts import PROMPT_VERSION
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import configure_crashloop, job, make_api, make_clients

SERVER_VARIABLES = ("WEBHOOK_TOKEN", "NOTIFIERS", "SLACK_WEBHOOK_URL")


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep the environment and any local .env file from changing the CLI settings."""
    for name in list(os.environ):
        if name.startswith(("KUBE_TRIAGE_", "LLM_")) or name in SERVER_VARIABLES:
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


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


def test_investigate_runs_the_agent_with_the_fake_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients, core, apps = make_clients()
    configure_crashloop(core, apps)
    monkeypatch.setattr(cli, "load_clients", lambda settings: clients)
    monkeypatch.setenv("LLM_PROVIDER", "fake")

    result = CliRunner().invoke(
        app, ["investigate", "-n", "demo", "-p", "payments-api-7fd767d755-fxhq5"]
    )

    assert result.exit_code == 0, result.output
    assert (
        "Triage report: ManualInvestigation on demo/payments-api-7fd767d755-fxhq5" in result.output
    )
    assert "Severity: not provided   Fingerprint:" in result.output
    assert "Category: unknown   Confidence: low" in result.output
    assert "Suggested commands (not executed by the agent)" in result.output
    assert f"using fake/fake with prompt {PROMPT_VERSION}" in result.output


def test_investigate_prints_json(monkeypatch: pytest.MonkeyPatch) -> None:
    clients, core, apps = make_clients()
    configure_crashloop(core, apps)
    monkeypatch.setattr(cli, "load_clients", lambda settings: clients)
    monkeypatch.setenv("LLM_PROVIDER", "fake")

    result = CliRunner().invoke(
        app,
        ["investigate", "-n", "demo", "-p", "payments-api-7fd767d755-fxhq5", "--json"],
    )

    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["incident"]["pod"] == "payments-api-7fd767d755-fxhq5"
    assert report["metadata"]["generated_by"] == "llm"


def test_investigate_rejects_invalid_llm_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.delenv("LLM_MODEL", raising=False)

    result = CliRunner().invoke(app, ["investigate", "-n", "demo", "-p", "web-1"])

    assert result.exit_code == 2
    assert "LLM_MODEL is required" in result.output


def test_serve_starts_uvicorn_with_the_webhook_app(monkeypatch: pytest.MonkeyPatch) -> None:
    clients, _, _ = make_clients()
    seen: dict[str, Any] = {}
    monkeypatch.setattr(cli, "load_clients", lambda settings: clients)
    monkeypatch.setattr(cli, "configure_json_logging", lambda: None)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: seen.update(app=app, **kwargs))
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    monkeypatch.setenv("KUBE_TRIAGE_SERVER_PORT", "9123")
    monkeypatch.setenv("WEBHOOK_TOKEN", "s3cr3t")

    result = CliRunner().invoke(app, ["serve"])

    assert result.exit_code == 0, result.output
    assert (seen["host"], seen["port"], seen["log_config"]) == ("127.0.0.1", 9123, None)
    with TestClient(seen["app"]) as client:
        assert client.get("/readyz").status_code == 200
        assert client.post("/webhook/alertmanager", json={}).status_code == 401


def test_serve_rejects_an_unknown_notifier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFIERS", "console,pagerduty")

    result = CliRunner().invoke(app, ["serve"])

    assert result.exit_code == 2
    assert "Unknown notifier pagerduty" in result.output


@pytest.mark.parametrize(
    ("provider", "agent_timeout", "expected_budget", "expected_request"),
    [
        ("ollama", None, 900.0, 900.0),
        ("bedrock", None, 300.0, 300.0),
        ("fake", None, 300.0, 300.0),
        ("ollama", 120.0, 120.0, 900.0),
    ],
)
def test_the_agent_gets_the_time_limits_of_its_provider(
    provider: str, agent_timeout: float | None, expected_budget: float, expected_request: float
) -> None:
    llm_settings = LLMSettings(_env_file=None, provider=provider, region="us-east-1")
    settings = Settings(_env_file=None, agent_timeout_seconds=agent_timeout)
    clients, _, _ = make_clients()

    agent = cli._agent(settings, llm_settings, create_llm(llm_settings), clients, None)

    assert agent.config.time_budget_seconds == expected_budget
    assert agent.config.llm_timeout_seconds == expected_request


def test_investigate_with_a_label_investigates_the_object_it_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.return_value = job("invoice-export", cron_job=None)
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])
    monkeypatch.setattr(cli, "load_clients", lambda settings: clients)
    monkeypatch.setenv("LLM_PROVIDER", "fake")

    result = CliRunner().invoke(
        app,
        ["investigate", "-n", "demo", "--alert-name", "JobFailed", "-l", "job_name=invoice-export"],
    )

    assert result.exit_code == 0, result.output
    assert "Investigating job_name=invoice-export in namespace demo with fake/fake." in (
        result.output
    )
    assert "Triage report: JobFailed on Job demo/invoice-export" in result.output
    assert mocks.batch.read_namespaced_job.call_args.args == ("invoice-export", "demo")
    mocks.core.read_namespaced_pod.assert_not_called()


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["-n", "demo", "-l", "job_name"], "Invalid label 'job_name'. Use KEY=VALUE"),
        (["-n", "demo", "-l", "=backup"], "Invalid label '=backup'"),
        (["-n", "demo", "-l", "pod=web-1"], "Set pod with its own option"),
        (["-p", "web-1"], "A pod needs a namespace"),
        ([], "Name a pod, a namespace, or a label"),
    ],
)
def test_investigate_rejects_an_incomplete_target(args: list[str], message: str) -> None:
    result = CliRunner().invoke(app, ["investigate", *args])

    assert result.exit_code == 2
    assert message in result.output
