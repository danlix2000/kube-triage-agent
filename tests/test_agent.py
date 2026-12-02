"""Tests for the nodes of the triage agent, using the fake LLM provider."""

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import create_autospec

import anthropic
import httpx
import httpx2
import pytest
from botocore.exceptions import EndpointConnectionError
from kubernetes import client as k8s
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from kube_triage_agent.agent import AgentConfig, TriageAgent, format_report_text, parse_alert
from kube_triage_agent.agent.graph import AgentState
from kube_triage_agent.agent.models import EvidenceRecord, ToolCallRecord
from kube_triage_agent.agent.report import is_connection_error
from kube_triage_agent.llm import LLM, FakeChatModel, FakeScript, LLMProviderName
from kube_triage_agent.prometheus import (
    ContainerMemory,
    ContainerMemoryReport,
    ContainerRestartReport,
    ContainerRestarts,
    PrometheusClient,
)
from kube_triage_agent.prompts import PROMPT_VERSION
from tests.builders import (
    alert,
    api_error,
    configure_crashloop,
    crashloop_pod,
    event,
    make_clients,
    minutes_ago,
    oomkilled_pod,
)

VALID_REPORT = {
    "summary": "payments-api exits on start because DATABASE_URL is not set.",
    "probable_root_cause": "The payments-api Deployment does not define DATABASE_URL.",
    "root_cause_category": "missing_config",
    "confidence": "high",
    "key_evidence": [
        {
            "source": "pod_logs",
            "detail": "fatal: required environment variable DATABASE_URL is not set",
        }
    ],
    "remediation_steps": ["Add DATABASE_URL to the payments-api container environment."],
    "suggested_commands": [
        {"command": "kubectl -n demo describe deployment payments-api", "purpose": "Check env."}
    ],
}


def tool_call(name: str, args: dict[str, Any] | None = None, call_id: str = "c1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args or {}, "id": call_id}])


def make_agent(
    *responses: Any,
    config: AgentConfig | None = None,
    prometheus: Any = None,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[TriageAgent, FakeScript, Any, Any]:
    clients, core, apps = make_clients()
    configure_crashloop(core, apps)
    script = FakeScript(responses)
    llm = LLM(model=FakeChatModel(script=script), provider=LLMProviderName.FAKE, model_name="fake")
    agent = TriageAgent(llm, clients, prometheus=prometheus, config=config, clock=clock)
    return agent, script, core, apps


def state_for(agent: TriageAgent, raw_alert: dict[str, Any] | None = None) -> AgentState:
    state: AgentState = {"alert": raw_alert or alert(), "started_at": 0.0}
    state.update(agent.parse_alert(state))
    state.update(agent.gather_evidence(state))
    return state


def sources(records: list[EvidenceRecord]) -> list[str]:
    return [record.source for record in records]


def fake_prometheus() -> Any:
    prometheus = create_autospec(PrometheusClient, instance=True)
    prometheus.container_memory.return_value = ContainerMemoryReport(
        namespace="demo",
        pod="p",
        window="900s",
        containers=[ContainerMemory(container="payments-api", limit_bytes=16777216)],
    )
    prometheus.container_restarts.return_value = ContainerRestartReport(
        namespace="demo",
        pod="p",
        window="900s",
        containers=[ContainerRestarts(container="payments-api", total_restarts=5)],
    )
    return prometheus


# parse_alert


def test_parse_alert_node_adds_the_incident() -> None:
    agent, _, _, _ = make_agent()

    update = agent.parse_alert({"alert": alert()})

    assert update["incident"] == parse_alert(alert())


# gather_evidence


def test_gather_evidence_for_crash_loop_collects_logs_owner_and_rollout() -> None:
    agent, _, core, _ = make_agent()

    evidence = state_for(agent)["evidence"]

    assert sources(evidence) == [
        "pod_status",
        "pod_events",
        "pod_logs",
        "owner_workload",
        "rollout_history",
    ]
    assert "DATABASE_URL is not set" in evidence[2].content
    assert all(record.ok for record in evidence)
    previous_calls = [
        c for c in core.read_namespaced_pod_log.call_args_list if c.kwargs.get("previous")
    ]
    assert len(previous_calls) == 1


def test_gather_evidence_for_oom_adds_node_and_memory() -> None:
    prometheus = fake_prometheus()
    agent, _, core, _ = make_agent(prometheus=prometheus)
    core.read_namespaced_pod.return_value = oomkilled_pod()

    evidence = state_for(agent, alert("ContainerOOMKilled"))["evidence"]

    assert sources(evidence) == [
        "pod_status",
        "pod_events",
        "pod_logs",
        "owner_workload",
        "node_conditions",
        "node_events",
        "container_memory",
        "container_restarts",
    ]
    prometheus.container_memory.assert_called_once_with("demo", "payments-api-7fd767d755-fxhq5")


def test_gather_evidence_for_pod_not_ready_skips_rollout_history() -> None:
    agent, _, _, apps = make_agent()

    evidence = state_for(agent, alert("PodNotReady"))["evidence"]

    assert "rollout_history" not in sources(evidence)
    apps.list_namespaced_replica_set.assert_not_called()


def test_gather_evidence_uses_symptoms_for_a_manual_investigation() -> None:
    agent, _, core, _ = make_agent()
    core.read_namespaced_pod.return_value = oomkilled_pod()

    evidence = state_for(agent, alert("ManualInvestigation"))["evidence"]

    assert "node_conditions" in sources(evidence)
    assert "rollout_history" in sources(evidence)


def test_gather_evidence_for_a_deleted_pod_uses_namespace_events() -> None:
    agent, _, core, _ = make_agent()
    core.read_namespaced_pod.side_effect = api_error(404, 'pods "x" not found', "Not Found")

    evidence = state_for(agent)["evidence"]

    assert sources(evidence) == ["pod_status", "pod_events", "namespace_events"]
    assert evidence[0].ok is False
    assert '"not_found"' in evidence[0].content


def test_gather_evidence_without_pod_or_namespace() -> None:
    agent, _, _, _ = make_agent()

    without_pod = state_for(agent, alert(pod=None))["evidence"]
    without_namespace = state_for(agent, {"labels": {"alertname": "KubeNodeNotReady"}})["evidence"]

    assert sources(without_pod) == ["namespace_events"]
    assert without_namespace == []


@pytest.mark.parametrize(
    ("standard_alert", "triage_alert"),
    [
        ("KubePodCrashLooping", "ContainerCrashLooping"),
        ("KubeContainerWaiting", "ContainerImagePullFailing"),
        ("KubePodNotReady", "PodNotReady"),
    ],
)
def test_gather_evidence_treats_kube_prometheus_stack_alerts_like_the_triage_rules(
    standard_alert: str, triage_alert: str
) -> None:
    standard, _, _, _ = make_agent(prometheus=fake_prometheus())
    triage, _, _, _ = make_agent(prometheus=fake_prometheus())

    standard_sources = sources(state_for(standard, alert(standard_alert))["evidence"])
    triage_sources = sources(state_for(triage, alert(triage_alert))["evidence"])

    assert standard_sources == triage_sources


def test_gather_evidence_for_kube_pod_not_ready_without_a_container_label() -> None:
    agent, _, _, apps = make_agent()
    raw_alert = alert("KubePodNotReady")
    del raw_alert["labels"]["container"]

    evidence = state_for(agent, raw_alert)["evidence"]

    assert sources(evidence) == [
        "pod_status",
        "pod_events",
        "pod_logs",
        "owner_workload",
        "services",
    ]
    apps.list_namespaced_replica_set.assert_not_called()


def test_gather_evidence_for_kube_pod_crash_looping_adds_rollout_and_restarts() -> None:
    prometheus = fake_prometheus()
    agent, _, _, _ = make_agent(prometheus=prometheus)

    evidence = state_for(agent, alert("KubePodCrashLooping", reason="CrashLoopBackOff"))["evidence"]

    assert sources(evidence) == [
        "pod_status",
        "pod_events",
        "pod_logs",
        "owner_workload",
        "rollout_history",
        "container_restarts",
    ]
    prometheus.container_memory.assert_not_called()


def test_gather_evidence_for_any_other_alert_with_a_pod_investigates_pod_and_workload() -> None:
    agent, _, _, _ = make_agent()

    evidence = state_for(agent, alert("CPUThrottlingHigh", severity="info"))["evidence"]

    assert sources(evidence) == [
        "pod_status",
        "pod_events",
        "pod_logs",
        "owner_workload",
        "rollout_history",
    ]


def test_gather_evidence_for_a_pending_pod_adds_namespace_events() -> None:
    agent, _, core, _ = make_agent()
    pending = crashloop_pod()
    assert pending.status is not None
    pending.status.phase = "Pending"
    pending.status.container_statuses = None
    core.read_namespaced_pod.return_value = pending

    evidence = state_for(agent, alert("KubePodNotReady"))["evidence"]

    assert sources(evidence)[-1] == "namespace_events"
    assert "rollout_history" not in sources(evidence)
    calls = core.list_namespaced_event.call_args_list
    selectors = [call.kwargs["field_selector"] for call in calls]
    assert "type=Warning" in selectors


def test_gather_evidence_redacts_tool_output() -> None:
    agent, _, core, _ = make_agent()
    core.read_namespaced_pod_log.side_effect = None
    core.read_namespaced_pod_log.return_value = "connecting with DB_PASSWORD=hunter2\n"

    evidence = state_for(agent)["evidence"]

    logs = next(record for record in evidence if record.source == "pod_logs")
    assert "hunter2" not in logs.content
    assert "DB_PASSWORD=[REDACTED]" in logs.content


# investigate


def test_investigate_stops_when_the_model_answers_without_tools() -> None:
    agent, script, _, _ = make_agent("The logs show DATABASE_URL is not set.")
    state = state_for(agent)

    update = agent.investigate(state)

    assert update["iterations"] == 1
    assert update["stop_reason"] == "model_finished"
    assert update["findings"] == "The logs show DATABASE_URL is not set."
    assert update["tool_calls"] == []
    assert "get_pod_logs" in script.tools_bound[0]
    prompt = script.prompts[0]
    assert "DATABASE_URL is not set" in str(prompt[1].content)


def test_investigate_runs_requested_tools_and_returns_their_output() -> None:
    agent, script, _, apps = make_agent(
        tool_call("get_rollout_history", {"deployment": "payments-api"}),
        "Revision 1 is the only revision.",
    )
    state = state_for(agent)
    apps.read_namespaced_deployment.reset_mock()

    update = agent.investigate(state)

    assert update["iterations"] == 2
    assert update["stop_reason"] == "model_finished"
    record = update["tool_calls"][0]
    assert record.name == "get_rollout_history"
    assert record.ok is True
    assert '"deployment": "payments-api"' in record.output
    apps.read_namespaced_deployment.assert_called_once()
    tool_messages = [m for m in script.prompts[1] if isinstance(m, ToolMessage)]
    assert tool_messages[0].content == record.output
    assert tool_messages[0].tool_call_id == "c1"


def test_investigate_enforces_the_iteration_limit() -> None:
    def always_call_a_tool(messages: list[BaseMessage]) -> AIMessage:
        return tool_call("get_pod_events", call_id=f"c{len(messages)}")

    agent, script, _, _ = make_agent(
        *[always_call_a_tool] * 10, config=AgentConfig(max_iterations=3)
    )
    state = state_for(agent)

    update = agent.investigate(state)

    assert update["iterations"] == 3
    assert update["stop_reason"] == "max_iterations"
    assert len(update["tool_calls"]) == 3
    assert len(script.prompts) == 3
    assert update["findings"] == ""


def test_investigate_enforces_the_time_budget() -> None:
    ticks: Iterator[float] = iter([0.0, 0.0, 100.0, 1000.0])
    agent, _, _, _ = make_agent(
        tool_call("get_pod_events"),
        tool_call("get_pod_events"),
        config=AgentConfig(time_budget_seconds=60),
        clock=lambda: next(ticks, 1000.0),
    )
    state = state_for(agent)

    update = agent.investigate(state)

    assert update["iterations"] == 1
    assert update["stop_reason"] == "time_limit"


async def wait_until_cancelled(cancelled: list[bool]) -> str:
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        cancelled.append(True)
        raise
    return "never"


def test_investigate_cancels_a_model_call_that_exceeds_the_time_budget() -> None:
    cancelled: list[bool] = []

    async def slow(messages: list[BaseMessage]) -> str:
        return await wait_until_cancelled(cancelled)

    agent, _, _, _ = make_agent(slow, config=AgentConfig(time_budget_seconds=0.2))
    state = state_for(agent)

    update = agent.investigate(state)

    assert cancelled == [True]
    assert update["iterations"] == 0
    assert update["stop_reason"] == "time_limit"
    assert "time budget" in update["errors"][0]


def test_a_model_call_that_times_out_does_not_delay_the_report() -> None:
    # A model server that serves one request at a time, like Ollama on a CPU.
    slot = asyncio.Lock()
    cancelled: list[bool] = []

    async def stuck(messages: list[BaseMessage]) -> str:
        async with slot:
            return await wait_until_cancelled(cancelled)

    async def report(messages: list[BaseMessage]) -> str:
        async with slot:
            return json.dumps(VALID_REPORT)

    agent, _, _, _ = make_agent(
        stuck, report, config=AgentConfig(time_budget_seconds=0.2, llm_timeout_seconds=30)
    )

    result = agent.run(alert())

    # Had the investigation call kept the slot, the report call would have waited for it
    # until its own limit and the report would have fallen back to the evidence.
    assert cancelled == [True]
    assert result.metadata.stop_reason == "time_limit"
    assert result.metadata.generated_by == "llm"
    assert result.root_cause_category.value == "missing_config"


def test_investigate_records_model_errors() -> None:
    def broken(messages: list[BaseMessage]) -> str:
        raise RuntimeError("connection refused")

    agent, _, _, _ = make_agent(broken)

    update = agent.investigate(state_for(agent))

    assert update["stop_reason"] == "model_error"
    assert "RuntimeError: connection refused" in update["errors"][0]


def test_investigate_handles_unknown_tools_invalid_arguments_and_too_many_calls() -> None:
    calls = [
        {"name": "delete_pod", "args": {}, "id": "a"},
        {"name": "get_pod_logs", "args": {"tail_lines": "many"}, "id": "b"},
        *[{"name": "get_pod_events", "args": {}, "id": f"e{i}"} for i in range(5)],
    ]
    agent, _, _, _ = make_agent(AIMessage(content="", tool_calls=calls), "done")

    update = agent.investigate(state_for(agent))

    records: list[ToolCallRecord] = update["tool_calls"]
    assert len(records) == 7
    assert records[0].ok is False
    assert "Unknown tool delete_pod" in records[0].output
    assert records[1].ok is False
    assert "failed" in records[1].output
    assert all(record.ok for record in records[2:5])
    assert all(not record.ok and "Skipped" in record.output for record in records[5:])
    assert update["stop_reason"] == "model_finished"


# report


def report_state(agent: TriageAgent) -> AgentState:
    state = state_for(agent)
    state.update(
        {"tool_calls": [], "findings": "", "iterations": 1, "stop_reason": "model_finished"}
    )
    return state


def test_report_parses_a_valid_reply() -> None:
    agent, script, _, _ = make_agent(json.dumps(VALID_REPORT))

    report = agent.report(report_state(agent))["triage_report"]

    assert report.metadata.generated_by == "llm"
    assert report.metadata.fallback_reason is None
    assert report.metadata.report_attempts == 1
    assert report.root_cause_category.value == "missing_config"
    assert report.confidence.value == "high"
    assert report.key_evidence[0].source == "pod_logs"
    assert report.suggested_commands[0].executed is False
    assert report.incident.alert_name == "ContainerCrashLooping"
    conversation = script.prompts[0]
    assert "DATABASE_URL is not set" in str(conversation[1].content)
    assert "- missing_config: A required environment variable" in str(conversation[0].content)
    assert "missing_config, invalid_config," in str(conversation[-1].content)
    assert "Do not call any tool" in str(conversation[-1].content)


def test_report_accepts_thinking_blocks_code_fences_and_loose_values() -> None:
    loose = {
        **VALID_REPORT,
        "root_cause_category": "Missing Config",
        "confidence": "HIGH",
        "key_evidence": ["fatal: required environment variable DATABASE_URL is not set"],
        "suggested_commands": ["kubectl -n demo get pods"],
    }
    reply = f"<think>\n</think>\nHere is the report:\n```json\n{json.dumps(loose)}\n```"
    agent, _, _, _ = make_agent(reply)

    report = agent.report(report_state(agent))["triage_report"]

    assert report.metadata.generated_by == "llm"
    assert report.root_cause_category.value == "missing_config"
    assert report.key_evidence[0].source == "unspecified"
    assert report.suggested_commands[0].command == "kubectl -n demo get pods"


def test_report_redacts_secrets_in_the_model_reply() -> None:
    leaky = {**VALID_REPORT, "summary": "The DSN postgres://app:s3cr3t@db/app is wrong."}
    agent, _, _, _ = make_agent(json.dumps(leaky))

    report = agent.report(report_state(agent))["triage_report"]

    assert "s3cr3t" not in report.summary


def test_report_retries_once_after_a_parse_failure() -> None:
    agent, script, _, _ = make_agent("not json at all", json.dumps(VALID_REPORT))

    report = agent.report(report_state(agent))["triage_report"]

    assert report.metadata.generated_by == "llm"
    assert report.metadata.report_attempts == 2
    retry_prompt = str(script.prompts[1][-1].content)
    assert "could not be used as the triage report" in retry_prompt
    assert "no JSON object" in retry_prompt
    assert "report attempt 1" in report.metadata.errors[0]


def test_report_retries_when_the_category_is_not_allowed() -> None:
    invalid = {**VALID_REPORT, "root_cause_category": "network"}
    agent, script, _, _ = make_agent(json.dumps(invalid), json.dumps(VALID_REPORT))

    report = agent.report(report_state(agent))["triage_report"]

    assert report.metadata.report_attempts == 2
    assert "root_cause_category" in str(script.prompts[1][-1].content)


def test_report_falls_back_to_evidence_after_two_parse_failures() -> None:
    agent, script, _, _ = make_agent("{broken", '{"summary": ""}')

    report = agent.report(report_state(agent))["triage_report"]

    assert len(script.prompts) == 2
    assert report.metadata.generated_by == "fallback"
    assert report.metadata.fallback_reason == "the model reply could not be parsed twice"
    assert report.metadata.report_attempts == 2
    assert report.root_cause_category.value == "unknown"
    assert report.confidence.value == "low"
    details = " ".join(item.detail for item in report.key_evidence)
    assert "exit code 1" in details
    assert "DATABASE_URL is not set" in details
    assert "Deployment payments-api has 0 of 1 replicas ready" in details
    assert report.suggested_commands
    assert all(command.executed is False for command in report.suggested_commands)
    assert "payments-api-7fd767d755-fxhq5" in report.suggested_commands[0].command


def test_fallback_report_redacts_raw_evidence_and_errors() -> None:
    def broken(messages: list[BaseMessage]) -> str:
        raise RuntimeError("connect to http://admin:hunter2@ollama:11434 failed")

    agent, _, core, _ = make_agent(broken)
    core.list_namespaced_event.return_value = k8s.CoreV1EventList(
        items=[event("Failed", "Error: DB_PASSWORD=hunter2 is rejected", last_seen=minutes_ago(1))]
    )

    report = agent.report(report_state(agent))["triage_report"]

    assert report.metadata.generated_by == "fallback"
    assert "Failed (x1)" in " ".join(item.detail for item in report.key_evidence)
    assert "hunter2" not in report.model_dump_json()


def test_report_falls_back_when_the_model_call_fails() -> None:
    def broken(messages: list[BaseMessage]) -> str:
        raise RuntimeError("model unavailable")

    agent, _, _, _ = make_agent(broken)

    report = agent.report(report_state(agent))["triage_report"]

    assert report.metadata.generated_by == "fallback"
    assert report.metadata.fallback_reason == "the model call failed: RuntimeError"
    assert report.metadata.report_attempts == 1
    assert "RuntimeError: model unavailable" in report.metadata.errors[-1]
    assert "could not connect" not in report.summary


# connection failures

OLLAMA_CONNECTION_ERROR = (
    "Failed to connect to Ollama. Please check that Ollama is downloaded, running and accessible."
)


def agent_with_provider(
    provider: LLMProviderName, *responses: Any, base_url: str | None = None
) -> TriageAgent:
    clients, core, apps = make_clients()
    configure_crashloop(core, apps)
    model = FakeChatModel(script=FakeScript(responses))
    llm = LLM(model=model, provider=provider, model_name="test", base_url=base_url)
    return TriageAgent(llm, clients)


def test_a_failed_connection_to_ollama_explains_how_to_fix_it() -> None:
    # The asynchronous Ollama client raises the ConnectError of httpx when nothing listens.
    def unreachable(messages: list[BaseMessage]) -> str:
        raise httpx.ConnectError("All connection attempts failed")

    agent = agent_with_provider(
        LLMProviderName.OLLAMA, unreachable, unreachable, base_url="http://172.18.0.1:11434"
    )

    report = agent.run(alert())

    assert report.metadata.generated_by == "fallback"
    assert report.summary == (
        "The model did not produce a usable report (the model call failed: ConnectError). "
        "The agent could not connect to Ollama at http://172.18.0.1:11434. Check that Ollama "
        "runs and that this endpoint is reachable from the agent. On Linux with a kind "
        "cluster, run make ollama-bridge on the host and keep it running. The key evidence "
        "below lists the main facts gathered for ContainerCrashLooping on "
        "demo/payments-api-7fd767d755-fxhq5."
    )


def test_a_failed_connection_to_a_hosted_model_explains_how_to_fix_it() -> None:
    def unreachable(messages: list[BaseMessage]) -> str:
        try:
            raise httpx.ConnectError("[Errno 111] Connection refused")
        except httpx.ConnectError as error:
            raise RuntimeError("Connection error.") from error

    agent = agent_with_provider(LLMProviderName.ANTHROPIC, unreachable, unreachable)

    report = agent.run(alert())

    assert report.metadata.generated_by == "fallback"
    assert "The agent could not connect to the model endpoint." in report.summary
    assert "ollama-bridge" not in report.summary


def caused_by(error: BaseException, cause: BaseException) -> BaseException:
    error.__cause__ = cause
    return error


# The Anthropic SDK sends its requests with httpx2, a separate fork of httpx.
ANTHROPIC_REQUEST = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ConnectionError(OLLAMA_CONNECTION_ERROR), True),
        (ConnectionRefusedError(111, "Connection refused"), True),
        (httpx.ConnectError("Connection refused"), True),
        (httpx.ConnectTimeout("Timed out while connecting"), True),
        (httpx2.ConnectError("Connection refused"), True),
        (
            EndpointConnectionError(endpoint_url="https://bedrock-runtime.us-east-1.amazonaws.com"),
            True,
        ),
        (anthropic.APIConnectionError(request=ANTHROPIC_REQUEST), True),
        (caused_by(RuntimeError("wrapped"), ConnectionError("refused")), True),
        (anthropic.APITimeoutError(request=ANTHROPIC_REQUEST), False),
        (httpx.ReadTimeout("The read operation timed out"), False),
        (TimeoutError("the call did not finish within 900 seconds"), False),
        (RuntimeError("model unavailable"), False),
    ],
)
def test_connection_errors_are_recognized(error: BaseException, expected: bool) -> None:
    assert is_connection_error(error) is expected


# full graph


def test_run_executes_every_node_and_returns_the_report() -> None:
    agent, script, _, _ = make_agent(
        tool_call("get_pod_logs", {"previous": True}),
        "DATABASE_URL is missing.",
        json.dumps(VALID_REPORT),
    )

    report = agent.run(alert())

    assert report.root_cause_category.value == "missing_config"
    assert report.metadata.iterations == 2
    assert report.metadata.tool_calls == 1
    assert report.metadata.stop_reason == "model_finished"
    assert report.metadata.llm == "fake/fake"
    assert report.metadata.prompt_version == PROMPT_VERSION
    # The report continues the investigation conversation instead of starting over.
    investigation, report_conversation = script.prompts[1], script.prompts[2]
    assert report_conversation[: len(investigation)] == investigation
    assert isinstance(report_conversation[2], AIMessage)
    assert report_conversation[2].tool_calls[0]["name"] == "get_pod_logs"
    assert isinstance(report_conversation[3], ToolMessage)
    assert report_conversation[4].content == "DATABASE_URL is missing."
    assert "Now write the triage report" in str(report_conversation[5].content)


def test_text_report_keeps_resource_names_on_one_line() -> None:
    pod = "payments-api-7fd767d755-h6v6h"
    detail = f"Back-off restarting failed container payments-api in pod {pod}"
    reply = {**VALID_REPORT, "key_evidence": [{"source": "pod_events", "detail": detail}]}
    agent, _, _, _ = make_agent("done", json.dumps(reply))

    text = format_report_text(agent.run(alert()))

    assert any(pod in line for line in text.splitlines())


def test_run_adds_up_the_tokens_that_the_provider_reports() -> None:
    def reply(content: str, tokens_in: int, tokens_out: int) -> AIMessage:
        usage = {
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
        }
        return AIMessage(content=content, usage_metadata=usage)

    agent, _, _, _ = make_agent(
        reply("", 1000, 10).model_copy(
            update={"tool_calls": tool_call("get_pod_events").tool_calls}
        ),
        reply("DATABASE_URL is missing.", 1500, 50),
        reply(json.dumps(VALID_REPORT), 1700, 200),
    )

    report = agent.run(alert())

    assert report.metadata.input_tokens == 4200
    assert report.metadata.output_tokens == 260


def test_run_leaves_tokens_unset_when_the_provider_reports_none() -> None:
    agent, _, _, _ = make_agent()

    report = agent.run(alert())

    assert report.metadata.input_tokens is None
    assert report.metadata.output_tokens is None


def test_run_with_the_default_fake_responses_is_deterministic() -> None:
    first, _, _, _ = make_agent()
    second, _, _, _ = make_agent()

    one = first.run(alert())
    two = second.run(alert())

    assert one.model_dump(exclude={"metadata"}) == two.model_dump(exclude={"metadata"})
    assert one.root_cause_category.value == "unknown"


def test_run_passes_pod_events_to_the_model() -> None:
    agent, script, core, _ = make_agent()
    core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    agent.run(alert())

    assert "[pod_events]" in str(script.prompts[0][1].content)


@pytest.mark.parametrize("limit", [1, 2])
def test_iteration_limit_is_configurable(limit: int) -> None:
    agent, _, _, _ = make_agent(
        *[tool_call("get_pod_events", call_id=f"c{i}") for i in range(5)],
        config=AgentConfig(max_iterations=limit),
    )

    report = agent.run(alert())

    assert report.metadata.iterations == limit
    assert report.metadata.stop_reason == "max_iterations"


def test_investigate_stops_when_the_transcript_reaches_its_size_limit() -> None:
    def always_call_a_tool(messages: list[BaseMessage]) -> AIMessage:
        return tool_call("get_pod_status", call_id=f"c{len(messages)}")

    agent, _, _, _ = make_agent(*[always_call_a_tool] * 5)
    state = state_for(agent)
    base_size = sum(len(str(m.content)) for m in agent._base_messages(state))
    agent.config = AgentConfig(max_transcript_chars=base_size + 3000)

    update = agent.investigate(state)

    assert update["stop_reason"] == "context_limit"
    assert 1 <= update["iterations"] < 5


def test_report_retries_when_the_model_calls_a_tool_instead() -> None:
    agent, script, _, _ = make_agent(
        tool_call("get_pod_events", call_id="r1"), json.dumps(VALID_REPORT)
    )

    report = agent.report(report_state(agent))["triage_report"]

    assert report.metadata.generated_by == "llm"
    assert report.metadata.report_attempts == 2
    assert "called a tool" in report.metadata.errors[0]
    retry_conversation = script.prompts[1]
    tool_result = retry_conversation[-2]
    assert isinstance(tool_result, ToolMessage)
    assert tool_result.tool_call_id == "r1"
    assert "could not be used as the triage report" in str(retry_conversation[-1].content)


def test_investigate_shortens_tool_output_to_the_room_left_in_the_conversation() -> None:
    agent, _, _, _ = make_agent(tool_call("get_pod_status"), "done")
    state = state_for(agent)
    base_size = sum(len(str(m.content)) for m in agent._base_messages(state))
    agent.config = AgentConfig(max_transcript_chars=base_size + 1000)

    update = agent.investigate(state)

    record = update["tool_calls"][0]
    assert len(record.output) <= 1000
    assert "[truncated " in record.output
    tool_message = next(m for m in update["messages"] if isinstance(m, ToolMessage))
    assert tool_message.content == record.output


def test_report_ignores_reasoning_that_a_thinking_model_writes_into_its_reply() -> None:
    # A thinking-only model with thinking disabled reasons in the reply, ending with a
    # closing think tag, and may mention JSON before the real answer.
    leaked = (
        'Okay, the user wants JSON. Something like {"summary": "draft"} would be wrong.\n'
        "</think>\n\n" + json.dumps(VALID_REPORT)
    )
    agent, _, _, _ = make_agent(leaked)

    report = agent.report(report_state(agent))["triage_report"]

    assert report.metadata.generated_by == "llm"
    assert report.metadata.report_attempts == 1
    assert report.root_cause_category.value == "missing_config"


def test_investigate_strips_leaked_reasoning_from_the_findings() -> None:
    agent, _, _, _ = make_agent("Let me think about the logs.\n</think>\nDATABASE_URL is missing.")

    update = agent.investigate(state_for(agent))

    assert update["findings"] == "DATABASE_URL is missing."
