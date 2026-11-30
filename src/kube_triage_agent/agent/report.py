"""Prompt formatting, parsing of the model report, and the evidence-based fallback report."""

import json
import re
from typing import Any

from pydantic import ValidationError

from kube_triage_agent.agent.models import (
    CATEGORY_DESCRIPTIONS,
    Confidence,
    EvidenceRecord,
    Incident,
    KeyEvidence,
    ReportDraft,
    RootCauseCategory,
    SuggestedCommand,
)
from kube_triage_agent.k8s.models import (
    ContainerState,
    OwnerWorkload,
    PodEvents,
    PodLogs,
    PodStatus,
)
from kube_triage_agent.llm.settings import LLMProviderName
from kube_triage_agent.redact import DEFAULT_REDACTOR
from kube_triage_agent.results import ToolError

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_THINK_END = "</think>"
_CODE_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_MAX_FACT_CHARS = 300


class ReportParseError(ValueError):
    """The model reply is not a valid triage report."""


def format_incident(incident: Incident) -> str:
    data = DEFAULT_REDACTOR.redact_data(incident.model_dump(mode="json", exclude_none=True))
    return json.dumps(data, ensure_ascii=False)


def format_evidence(records: list[EvidenceRecord]) -> str:
    if not records:
        return "No evidence could be gathered."
    return "\n\n".join(f"[{record.source}] {record.title}\n{record.content}" for record in records)


def format_categories() -> str:
    return "\n".join(
        f"- {category.value}: {text}" for category, text in CATEGORY_DESCRIPTIONS.items()
    )


def strip_reasoning(text: str) -> str:
    """Remove the reasoning that a thinking model writes before its answer.

    Thinking-only models, such as Qwen3-4B-Thinking-2507, reason even when thinking is
    disabled. Their reasoning then appears in the reply and ends with a closing think tag
    that has no opening tag, so everything up to the last closing tag is removed.
    """
    cleaned = _THINK_BLOCK.sub("", text)
    closing = cleaned.lower().rfind(_THINK_END)
    if closing >= 0:
        cleaned = cleaned[closing + len(_THINK_END) :]
    return cleaned.strip()


def extract_json(text: str) -> dict[str, Any]:
    """Find the JSON object in a model reply, ignoring reasoning and code fences."""
    cleaned = strip_reasoning(text)
    fenced = _CODE_FENCE.search(cleaned)
    if fenced:
        cleaned = fenced.group(1).strip()
    start = cleaned.find("{")
    if start < 0:
        raise ReportParseError("the reply contains no JSON object.")
    try:
        value, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    except json.JSONDecodeError as error:
        raise ReportParseError(
            f"the JSON is invalid: {error.msg} at position {error.pos}."
        ) from error
    if not isinstance(value, dict):
        raise ReportParseError("the reply is JSON but not an object.")
    return value


def parse_report_draft(text: str) -> ReportDraft:
    """Parse and validate the report in a model reply, redacting every string in it."""
    data = DEFAULT_REDACTOR.redact_data(extract_json(text))
    try:
        return ReportDraft.model_validate(data)
    except ValidationError as error:
        problems = ". ".join(
            f"{'.'.join(str(part) for part in issue['loc']) or 'report'}: {issue['msg']}"
            for issue in error.errors()[:5]
        )
        raise ReportParseError(f"the JSON does not match the format ({problems}).") from error


def _describe_state(state: ContainerState) -> str:
    parts: list[str] = [state.state]
    if state.reason:
        parts.append(state.reason)
    if state.exit_code is not None:
        parts.append(f"exit code {state.exit_code}")
    return ", ".join(parts)


def _shorten(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _MAX_FACT_CHARS else text[: _MAX_FACT_CHARS - 3] + "..."


def _facts(record: EvidenceRecord) -> list[KeyEvidence]:
    result = record.result
    source = record.source
    if isinstance(result, ToolError):
        return [KeyEvidence(source=source, detail=_shorten(f"{result.error}: {result.message}"))]
    if isinstance(result, PodStatus):
        facts = [KeyEvidence(source=source, detail=f"Pod phase is {result.phase}.")]
        for container in result.containers:
            detail = (
                f"Container {container.name}: {_describe_state(container.state)}, "
                f"ready {container.ready}, {container.restart_count} restarts"
            )
            if container.last_termination is not None:
                detail += f", last termination {_describe_state(container.last_termination)}"
            facts.append(KeyEvidence(source=source, detail=detail + "."))
        return facts
    if isinstance(result, PodEvents):
        warnings = [e for e in result.events if e.type == "Warning"][-3:]
        return [
            KeyEvidence(source=source, detail=_shorten(f"{e.reason} (x{e.count}): {e.message}"))
            for e in warnings
        ]
    if isinstance(result, PodLogs):
        lines = [line for line in result.text.splitlines() if line.strip()]
        if lines:
            detail = DEFAULT_REDACTOR.redact(lines[-1])
            return [KeyEvidence(source=source, detail=_shorten(f"Last log line: {detail}"))]
        return []
    if isinstance(result, OwnerWorkload) and result.workload is not None:
        workload = result.workload
        return [
            KeyEvidence(
                source=source,
                detail=f"{workload.kind} {workload.name} has {workload.ready_replicas} of "
                f"{workload.desired_replicas} replicas ready.",
            )
        ]
    return []


# Names of exception classes, or of their base classes, that mean that the client could
# not open a connection to the model: the ConnectionError that the Ollama client raises,
# httpx, the Anthropic and OpenAI clients, and botocore for Bedrock. The names avoid
# importing the optional clients. Timeouts after the connection was opened do not count.
_CONNECTION_ERRORS = frozenset(
    {"ConnectionError", "ConnectError", "ConnectTimeout", "APIConnectionError"}
)
_NOT_CONNECTION_ERRORS = frozenset({"APITimeoutError", "ReadTimeout", "ReadTimeoutError"})


def is_connection_error(error: BaseException) -> bool:
    """Whether the error, or an error that caused it, is a failed connection to the model."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        names = {cls.__name__ for cls in type(current).__mro__}
        if names & _CONNECTION_ERRORS and not names & _NOT_CONNECTION_ERRORS:
            return True
        current = current.__cause__ or current.__context__
    return False


def connection_hint(provider: LLMProviderName, base_url: str | None) -> str:
    """Explain how to fix a failed connection to the model of the provider."""
    if provider is LLMProviderName.OLLAMA:
        where = f" at {base_url}" if base_url else ""
        return (
            f"The agent could not connect to Ollama{where}. Check that Ollama runs and that "
            "this endpoint is reachable from the agent. On Linux with a kind cluster, run "
            "make ollama-bridge on the host and keep it running."
        )
    return (
        "The agent could not connect to the model endpoint. Check that the endpoint is "
        "reachable from the agent, including any proxy, firewall, or NetworkPolicy egress rule."
    )


def fallback_report(
    incident: Incident, evidence: list[EvidenceRecord], reason: str, hint: str | None = None
) -> ReportDraft:
    """Build a low confidence report from the raw evidence, without the model.

    hint explains how to fix the failure, such as a failed connection to the model, and
    becomes part of the summary.
    """
    key_evidence = [fact for record in evidence for fact in _facts(record)]
    commands: list[SuggestedCommand] = []
    if incident.namespace and incident.pod:
        namespace, pod = incident.namespace, incident.pod
        container = f" -c {incident.container}" if incident.container else ""
        commands = [
            SuggestedCommand(
                command=f"kubectl describe pod {pod} -n {namespace}",
                purpose="Show the pod status, container states, and recent events.",
            ),
            SuggestedCommand(
                command=f"kubectl logs {pod} -n {namespace}{container} --previous",
                purpose="Show the log of the previous container instance.",
            ),
        ]
    summary = f"The model did not produce a usable report ({reason})."
    if hint:
        summary += f" {hint}"
    summary += (
        f" The key evidence below lists the main facts gathered for {incident.alert_name} "
        f"on {incident.target}."
    )
    return ReportDraft(
        summary=summary,
        probable_root_cause="Not determined. Review the key evidence to find the root cause.",
        root_cause_category=RootCauseCategory.UNKNOWN,
        confidence=Confidence.LOW,
        key_evidence=key_evidence,
        remediation_steps=[
            "Review the key evidence, especially container exit codes, warning events, and the "
            "last log lines.",
            "Run the suggested commands to inspect the pod in more detail.",
        ],
        suggested_commands=commands,
    )
