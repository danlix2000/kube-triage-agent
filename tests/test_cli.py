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
from kube_triage_agent.evaluation import ClusterError
from kube_triage_agent.evidence import EvidenceItem
from kube_triage_agent.k8s import KubeConfigError
from kube_triage_agent.k8s.models import PodLogs
from kube_triage_agent.llm import LLMSettings, create_llm
from kube_triage_agent.prompts import PROMPT_VERSION
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import (
    FakeCluster,
    configure_crashloop,
    crashloop_pod,
    job,
    make_api,
    make_clients,
)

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


# kube-triage eval

SCENARIOS_DIR = str(Path(__file__).resolve().parent.parent / "scenarios")


@pytest.fixture
def eval_cluster(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Run eval against mocked clients and a fake cluster where crashloop fails at once."""
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[crashloop_pod()])
    state: dict[str, Any] = {"cluster": FakeCluster()}

    def kubectl(context: str) -> FakeCluster:
        state["context"] = context
        cluster: FakeCluster = state["cluster"]
        return cluster

    def fake_load_clients(settings: Settings) -> Any:
        state["settings"] = settings
        return clients

    monkeypatch.setattr(cli, "load_clients", fake_load_clients)
    monkeypatch.setattr(cli, "kube_context", lambda context: context or "kind-kube-triage")
    monkeypatch.setattr(cli, "Kubectl", kubectl)
    monkeypatch.setenv("LLM_PROVIDER", "fake")
    return state


def eval_args(*args: str) -> list[str]:
    return ["eval", "--scenarios-dir", SCENARIOS_DIR, "--scenario", "crashloop", *args]


def test_eval_scores_each_run_and_writes_the_results(
    eval_cluster: dict[str, Any], tmp_path: Path
) -> None:
    result = CliRunner().invoke(app, eval_args("--runs", "2", "--output", "out"))

    assert result.exit_code == 0, result.output
    assert eval_cluster["context"] == "kind-kube-triage"
    assert eval_cluster["settings"].kube_context == "kind-kube-triage"
    assert eval_cluster["cluster"].calls == [
        ("prepare", "eval-crashloop"),
        ("apply", "eval-crashloop"),
        ("teardown", "eval-crashloop"),
    ]
    lines = (tmp_path / "out" / "runs.jsonl").read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    assert [(r["model"], r["run"], r["status"]) for r in records] == [
        ("fake:fake", 1, "scored"),
        ("fake:fake", 2, "scored"),
    ]
    assert records[0]["reported_category"] == "unknown"
    assert records[0]["cost"] is None
    summary = (tmp_path / "out" / "summary.md").read_text(encoding="utf-8")
    assert "| fake:fake | 2 | 0% (0/2) | 0% (0/2) | 0% (0/2) | 0 |" in summary
    assert "Median cost" not in summary
    assert "crashloop: waits until a container of payments-api restarts." in result.output
    assert "By model" in result.stdout
    assert "fake:fake" in result.stdout


def test_eval_writes_to_a_new_directory_by_default(
    eval_cluster: dict[str, Any], tmp_path: Path
) -> None:
    result = CliRunner().invoke(app, eval_args())

    assert result.exit_code == 0, result.output
    (directory,) = (tmp_path / "eval-results").iterdir()
    assert (directory / "runs.jsonl").is_file()
    assert (directory / "summary.md").is_file()


def test_eval_adds_the_cost_columns_with_a_prices_file(
    eval_cluster: dict[str, Any], tmp_path: Path
) -> None:
    (tmp_path / "eval-prices.yaml").write_text(
        'models:\n  "fake:fake":\n    input_per_million_tokens: 1\n'
        "    output_per_million_tokens: 2\n",
        encoding="utf-8",
    )

    result = CliRunner().invoke(app, eval_args("--output", "out"))

    assert result.exit_code == 0, result.output
    assert "Median cost (USD)" in (tmp_path / "out" / "summary.md").read_text(encoding="utf-8")


def test_eval_fails_when_a_run_cannot_be_scored(eval_cluster: dict[str, Any]) -> None:
    eval_cluster["cluster"] = FakeCluster(fail="apply")

    result = CliRunner().invoke(app, eval_args("--output", "out"))

    assert result.exit_code == 1
    assert "The evaluation had errors. Runs that could not be scored: 1." in result.output
    assert eval_cluster["cluster"].calls[-1] == ("teardown", "eval-crashloop")


def test_eval_fails_when_a_namespace_is_not_deleted(eval_cluster: dict[str, Any]) -> None:
    eval_cluster["cluster"] = FakeCluster(fail="teardown")

    result = CliRunner().invoke(app, eval_args("--output", "out"))

    assert result.exit_code == 1
    assert "The namespace eval-crashloop was not deleted" in result.output


def test_eval_refuses_a_directory_with_results(
    eval_cluster: dict[str, Any], tmp_path: Path
) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "runs.jsonl").write_text("{}\n", encoding="utf-8")

    result = CliRunner().invoke(app, eval_args("--output", "out"))

    assert result.exit_code == 2
    assert "already holds the results of an evaluation" in result.output
    assert eval_cluster["cluster"].calls == []


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--scenario", "nope"], "Unknown scenario: nope."),
        (["--model", "nope:x"], "Invalid --model nope:x"),
        (["--model", "openai"], "LLM_MODEL is required for the openai provider"),
        (["--prices", "missing.yaml"], "Could not read the prices file missing.yaml"),
    ],
)
def test_eval_rejects_invalid_options(
    eval_cluster: dict[str, Any], args: list[str], message: str
) -> None:
    result = CliRunner().invoke(app, eval_args(*args))

    assert result.exit_code == 2
    assert message in result.output
    assert eval_cluster["cluster"].calls == []


def test_eval_reports_a_missing_kubeconfig(
    eval_cluster: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(context: str | None) -> str:
        raise ClusterError("Could not read the current kubeconfig context: no configuration")

    monkeypatch.setattr(cli, "kube_context", missing)

    result = CliRunner().invoke(app, eval_args())

    assert result.exit_code == 1
    assert "no configuration" in result.output


def test_eval_models_name_provider_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_MODEL", "qwen3:4b-instruct")

    named = cli._eval_llms(["ollama:qwen3:8b", "fake", "fake:fake", "ollama"])
    configured = cli._eval_llms(None)

    # A provider alone gets its default model, not the LLM_MODEL of the configured provider,
    # and a model named twice is evaluated once.
    assert [f"{llm.provider.value}:{llm.model_name}" for _, llm in named] == [
        "ollama:qwen3:8b",
        "fake:fake",
    ]
    assert [f"{llm.provider.value}:{llm.model_name}" for _, llm in configured] == [
        "ollama:qwen3:4b-instruct"
    ]


def test_eval_reports_a_chaos_scenario_without_chaos_mesh(eval_cluster: dict[str, Any]) -> None:
    eval_cluster["cluster"] = FakeCluster(fail="check")
    args = ["eval", "--scenarios-dir", SCENARIOS_DIR, "--scenario", "backend-partition"]

    result = CliRunner().invoke(app, [*args, "--output", "out"])

    assert result.exit_code == 1
    assert (
        "backend-partition: applies NetworkChaos backend-partition to the healthy demo app, "
        "then waits until a running pod of frontend is not ready and has a warning event."
    ) in result.output
    assert "Chaos scenarios need Chaos Mesh, which make chaos-install installs." in result.output
    assert eval_cluster["cluster"].calls == [
        ("prepare", "eval-backend-partition"),
        ("apply", "eval-backend-partition"),
        ("check", "eval-backend-partition"),
        ("teardown", "eval-backend-partition"),
    ]
