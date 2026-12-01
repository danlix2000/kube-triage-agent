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
    AutoscalerList,
    AutoscalerStatus,
    ContainerState,
    CronJobStatus,
    Event,
    JobStatus,
    NamespaceEvents,
    NodeConditions,
    NodeEvents,
    OwnerWorkload,
    PersistentVolumeClaimStatus,
    PodEvents,
    PodLogs,
    PodStatus,
    ServiceEndpoints,
    ServiceEndpointsList,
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
    """List every root cause category with when it applies, for the system prompt."""
    return "\n".join(
        f"- {category.value}: {text}" for category, text in CATEGORY_DESCRIPTIONS.items()
    )


def format_category_names() -> str:
    """List the names of the root cause categories, for the report prompt."""
    return ", ".join(category.value for category in RootCauseCategory)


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


def _warning_details(events: list[Event], count: int = 3) -> list[str]:
    warnings = [e for e in events if e.type == "Warning"][-count:]
    return [f"{e.reason} (x{e.count}): {e.message}" for e in warnings]


def _last_log_line(logs: PodLogs) -> str | None:
    lines = [line for line in logs.text.splitlines() if line.strip()]
    return f"Last log line: {DEFAULT_REDACTOR.redact(lines[-1])}" if lines else None


def _job_details(job: JobStatus) -> list[str]:
    details = [
        f"Job {job.name} has {job.active} active, {job.succeeded} succeeded, and {job.failed} "
        "failed pods."
    ]
    # A failing Job has the FailureTarget condition first and the Failed condition once its
    # pods have terminated, both with the same reason, so only one of them is reported.
    failed = [c for c in job.conditions if c.status == "True" and c.type == "Failed"] or [
        c for c in job.conditions if c.status == "True" and c.type == "FailureTarget"
    ]
    details += [f"Job condition {c.type}: {c.reason}: {c.message}" for c in failed]
    if isinstance(job.failed_pods, list) and job.failed_pods:
        newest = job.failed_pods[0]
        logs = [log for log in newest.logs if isinstance(log, PodLogs)]
        line = _last_log_line(logs[0]) if logs else None
        if line:
            details.append(f"Failed pod {newest.name}: {line}")
    if isinstance(job.events, list):
        details += _warning_details(job.events, 2)
    return details


def _autoscaler_detail(autoscaler: AutoscalerStatus) -> str:
    detail = (
        f"HorizontalPodAutoscaler {autoscaler.name} of {autoscaler.scale_target} has "
        f"{autoscaler.current_replicas} current and {autoscaler.desired_replicas} desired "
        f"replicas, between {autoscaler.min_replicas} and {autoscaler.max_replicas}."
    )
    limited = [
        c for c in autoscaler.conditions if c.type == "ScalingLimited" and c.status == "True"
    ]
    if limited:
        detail += f" ScalingLimited: {limited[0].reason}: {limited[0].message}"
    return detail


def _service_detail(service: ServiceEndpoints) -> str:
    detail = (
        f"Service {service.name} has {service.ready_endpoints} ready and "
        f"{service.not_ready_endpoints} not ready endpoints"
    )
    if isinstance(service.selected_pods, int):
        selector = ",".join(f"{key}={value}" for key, value in sorted(service.selector.items()))
        detail += f", and its selector {selector} matches {service.selected_pods} pods"
    if service.pod_label_values:
        found = "; ".join(
            f"{key} is {', '.join(values) or 'not set'}"
            for key, values in sorted(service.pod_label_values.items())
        )
        detail += f". On the pods of the namespace, {found}"
    return detail + "."


def _details(result: object) -> list[str]:
    """Describe the main facts of a tool result in short sentences."""
    if isinstance(result, ToolError):
        return [f"{result.error}: {result.message}"]
    if isinstance(result, PodStatus):
        details = [f"Pod phase is {result.phase}."]
        for container in result.containers:
            detail = (
                f"Container {container.name}: {_describe_state(container.state)}, "
                f"ready {container.ready}, {container.restart_count} restarts"
            )
            if container.last_termination is not None:
                detail += f", last termination {_describe_state(container.last_termination)}"
            details.append(detail + ".")
        return details
    if isinstance(result, PodEvents | NamespaceEvents | NodeEvents):
        return _warning_details(result.events)
    if isinstance(result, PodLogs):
        line = _last_log_line(result)
        return [line] if line else []
    if isinstance(result, OwnerWorkload) and result.workload is not None:
        workload = result.workload
        return [
            f"{workload.kind} {workload.name} has {workload.ready_replicas} of "
            f"{workload.desired_replicas} replicas ready."
        ]
    if isinstance(result, NodeConditions):
        flags = [
            label
            for label, value in (
                ("memory pressure", result.memory_pressure),
                ("disk pressure", result.disk_pressure),
                ("PID pressure", result.pid_pressure),
                ("network unavailable", result.network_unavailable),
                ("unschedulable", result.unschedulable),
            )
            if value
        ]
        return [f"Node {result.name}: ready {result.ready}, {', '.join(flags) or 'no pressure'}."]
    if isinstance(result, PersistentVolumeClaimStatus):
        storage_class = result.storage_class or "none"
        details = [
            f"PersistentVolumeClaim {result.name} is {result.phase} with StorageClass "
            f"{storage_class}."
        ]
        if isinstance(result.storage_class_details, ToolError):
            details.append(result.storage_class_details.message)
        if isinstance(result.events, list):
            details += _warning_details(result.events, 2)
        return details
    if isinstance(result, JobStatus):
        return _job_details(result)
    if isinstance(result, CronJobStatus):
        succeeded = result.last_successful_time or "no recorded time"
        return [
            f"CronJob {result.name} with schedule {result.schedule} was last scheduled at "
            f"{result.last_schedule_time} and last succeeded at {succeeded}."
        ]
    if isinstance(result, AutoscalerStatus):
        return [_autoscaler_detail(result)]
    if isinstance(result, AutoscalerList):
        return [_autoscaler_detail(autoscaler) for autoscaler in result.autoscalers[:3]]
    if isinstance(result, ServiceEndpoints):
        return [_service_detail(result)]
    if isinstance(result, ServiceEndpointsList):
        return [_service_detail(service) for service in result.services[:3]]
    return []


def _facts(record: EvidenceRecord) -> list[KeyEvidence]:
    return [
        KeyEvidence(source=record.source, detail=_shorten(detail))
        for detail in _details(record.result)
    ]


def _fallback_commands(incident: Incident) -> list[SuggestedCommand]:
    """Return kubectl commands that show the object of the alert in more detail."""
    subject = incident.subject
    if subject is not None:
        scope = f" -n {subject.namespace}" if subject.namespace else ""
        return [
            SuggestedCommand(
                command=f"kubectl describe {subject.kind.lower()} {subject.name}{scope}",
                purpose=f"Show the status, conditions, and recent events of the {subject.kind}.",
            )
        ]
    if incident.namespace and incident.pod:
        namespace, pod = incident.namespace, incident.pod
        container = f" -c {incident.container}" if incident.container else ""
        return [
            SuggestedCommand(
                command=f"kubectl describe pod {pod} -n {namespace}",
                purpose="Show the pod status, container states, and recent events.",
            ),
            SuggestedCommand(
                command=f"kubectl logs {pod} -n {namespace}{container} --previous",
                purpose="Show the log of the previous container instance.",
            ),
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
    commands = _fallback_commands(incident)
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
            "Run the suggested commands to inspect the affected object in more detail.",
        ],
        suggested_commands=commands,
    )
