"""Tests for the read-only tools that the model can call during the investigation."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from kubernetes import client as k8s
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool

from kube_triage_agent.agent import AgentConfig, TriageAgent, parse_alert
from kube_triage_agent.agent.context import ToolContext
from kube_triage_agent.agent.graph import AgentState
from kube_triage_agent.agent.tools import build_tools
from kube_triage_agent.llm import LLM, FakeChatModel, FakeScript, LLMProviderName
from tests.builders import (
    ApiMocks,
    alert,
    autoscaler,
    claim,
    configure_crashloop,
    cron_job,
    endpoint,
    endpoint_slice,
    job,
    job_pod,
    make_api,
    service,
)

ARCHITECTURE = Path(__file__).resolve().parent.parent / "docs" / "architecture.md"
NEW_TOOLS = (
    "get_node_events",
    "get_pvc_status",
    "get_job_status",
    "get_cronjob_status",
    "get_autoscaler_status",
    "get_service_endpoints",
)


def tools_for(max_chars: int = 8000) -> tuple[dict[str, BaseTool], ApiMocks]:
    clients, mocks = make_api()
    context = ToolContext(incident=parse_alert(alert()), clients=clients, max_chars=max_chars)
    return {tool.name: tool for tool in build_tools(context)}, mocks


def call(tools: dict[str, BaseTool], name: str, **arguments: Any) -> Any:
    return json.loads(str(tools[name].invoke(arguments)))


def test_the_model_is_offered_every_new_tool() -> None:
    tools, _ = tools_for()

    assert set(NEW_TOOLS) <= set(tools)


def test_every_tool_is_listed_in_the_architecture_document() -> None:
    tools, _ = tools_for()
    document = ARCHITECTURE.read_text(encoding="utf-8")

    for name in tools:
        assert f"`{name}`" in document, name


def test_pvc_tool_reads_the_claim_in_the_namespace_of_the_alert() -> None:
    tools, mocks = tools_for()
    mocks.core.read_namespaced_persistent_volume_claim.return_value = claim(storage_class="")
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    output = call(tools, "get_pvc_status", pvc="data")

    assert (output["name"], output["phase"]) == ("data", "Pending")
    assert mocks.core.read_namespaced_persistent_volume_claim.call_args.args == ("data", "demo")


def test_job_tool_cuts_each_log_to_a_quarter_of_the_output_limit() -> None:
    tools, mocks = tools_for(max_chars=4000)
    mocks.batch.read_namespaced_job.return_value = job()
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[job_pod("backup-a")])
    mocks.core.read_namespaced_pod_log.return_value = "\n".join(f"line {i}" for i in range(2000))
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    output = call(tools, "get_job_status", job="backup-29000000")

    log = output["failed_pods"][0]["logs"][0]
    assert log["truncated"] is True
    assert len(log["text"]) <= 1000
    assert mocks.batch.read_namespaced_job.call_args.args == ("backup-29000000", "demo")


def test_job_tool_output_is_redacted() -> None:
    tools, mocks = tools_for()
    mocks.batch.read_namespaced_job.return_value = job()
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[job_pod("backup-a")])
    mocks.core.read_namespaced_pod_log.return_value = "connecting with DB_PASSWORD=hunter2\n"
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    text = str(tools["get_job_status"].invoke({"job": "backup-29000000"}))

    assert "hunter2" not in text
    assert "DB_PASSWORD=[REDACTED]" in text


def test_cronjob_tool_reads_the_cronjob_in_the_namespace_of_the_alert() -> None:
    tools, mocks = tools_for()
    mocks.batch.read_namespaced_cron_job.return_value = cron_job()

    output = call(tools, "get_cronjob_status", cronjob="backup")

    assert output["schedule"] == "*/30 * * * *"
    assert mocks.batch.read_namespaced_cron_job.call_args.args == ("backup", "demo")


def test_autoscaler_tool_lists_without_a_name_and_reads_with_one() -> None:
    tools, mocks = tools_for()
    mocks.autoscaling.list_namespaced_horizontal_pod_autoscaler.return_value = (
        k8s.V2HorizontalPodAutoscalerList(items=[autoscaler()])
    )
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.return_value = autoscaler()

    listed = call(tools, "get_autoscaler_status")
    one = call(tools, "get_autoscaler_status", autoscaler="web")

    assert listed["total"] == 1
    assert one["scale_target"] == "Deployment/web"
    read = mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.call_args
    assert read.args == ("web", "demo")


def test_service_tool_lists_without_a_name_and_reads_with_one() -> None:
    tools, mocks = tools_for()
    mocks.core.list_namespaced_service.return_value = k8s.V1ServiceList(items=[service("db")])
    mocks.core.read_namespaced_service.return_value = service("db")
    mocks.discovery.list_namespaced_endpoint_slice.return_value = k8s.V1EndpointSliceList(
        items=[endpoint_slice("db", endpoint("db-0", ready=False))]
    )

    listed = call(tools, "get_service_endpoints")
    one = call(tools, "get_service_endpoints", service="db")

    assert [s["name"] for s in listed["services"]] == ["db"]
    assert "endpoints" not in listed["services"][0]
    assert one["not_ready_endpoints"] == 1
    assert one["endpoints"][0]["target"] == "Pod/db-0"


def test_node_events_tool_uses_the_requested_window() -> None:
    tools, mocks = tools_for()

    output = call(tools, "get_node_events", node="kube-triage-worker", minutes=15)

    since = datetime.fromisoformat(output["since"])
    assert abs(datetime.now(UTC) - since - timedelta(minutes=15)) < timedelta(minutes=1)
    assert mocks.core.list_event_for_all_namespaces.called


def test_node_events_tool_rejects_a_window_beyond_six_hours() -> None:
    tools, _ = tools_for()

    with pytest.raises(ValueError, match="minutes"):
        tools["get_node_events"].invoke({"node": "kube-triage-worker", "minutes": 361})


def test_investigate_loop_runs_a_new_tool_within_its_limits() -> None:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    mocks.core.read_namespaced_service.return_value = service("db")
    calls = [
        {"name": "get_service_endpoints", "args": {"service": "db"}, "id": "s1"},
        {"name": "get_pvc_status", "args": {"pvc": "data"}, "id": "s2"},
    ]
    script = FakeScript([AIMessage(content="", tool_calls=calls), "db has no ready endpoints."])
    llm = LLM(model=FakeChatModel(script=script), provider=LLMProviderName.FAKE, model_name="fake")
    agent = TriageAgent(llm, clients, config=AgentConfig(max_tool_calls_per_turn=1))
    state: AgentState = {"alert": alert(), "started_at": 0.0}
    state.update(agent.parse_alert(state))

    update = agent.investigate(state)

    records = update["tool_calls"]
    assert [(r.name, r.ok) for r in records] == [
        ("get_service_endpoints", True),
        ("get_pvc_status", False),
    ]
    assert '"ready_endpoints": 0' in records[0].output
    assert "Skipped" in records[1].output
    assert set(NEW_TOOLS) <= set(script.tools_bound[0])
    mocks.core.read_namespaced_persistent_volume_claim.assert_not_called()
