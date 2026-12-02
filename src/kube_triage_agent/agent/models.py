"""Data models of the triage agent: the incident, the evidence, and the report."""

import re
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from kube_triage_agent.agent.subject import AlertSubject, find_subject


class RootCauseCategory(StrEnum):
    """Root cause categories. A test keeps them in sync with scenarios/categories.yaml."""

    MISSING_CONFIG = "missing_config"
    INVALID_CONFIG = "invalid_config"
    OOM = "oom"
    IMAGE_NOT_FOUND = "image_not_found"
    PROBE_MISCONFIGURATION = "probe_misconfiguration"
    STORAGE = "storage"
    JOB_FAILURE = "job_failure"
    SCALING_LIMIT = "scaling_limit"
    DEPENDENCY_FAILURE = "dependency_failure"
    PERMISSION_DENIED = "permission_denied"
    NODE_PRESSURE = "node_pressure"
    UNKNOWN = "unknown"


# When each category applies. The system prompt lists these descriptions, so they name the
# evidence that identifies each category.
CATEGORY_DESCRIPTIONS = {
    RootCauseCategory.MISSING_CONFIG: (
        "A required environment variable, ConfigMap, ConfigMap key, or configuration file "
        "does not exist."
    ),
    RootCauseCategory.INVALID_CONFIG: (
        "Configuration is present but holds a value that the application rejects."
    ),
    RootCauseCategory.OOM: (
        "A container used more memory than its own limit and was killed with the reason "
        "OOMKilled and exit code 137."
    ),
    RootCauseCategory.IMAGE_NOT_FOUND: (
        "The container image or tag does not exist in the registry, so the pull fails with "
        "ErrImagePull or ImagePullBackOff."
    ),
    RootCauseCategory.PROBE_MISCONFIGURATION: (
        "The application runs, but a liveness, readiness, or startup probe checks a port, "
        "path, or command that it does not serve."
    ),
    RootCauseCategory.STORAGE: (
        "A PersistentVolumeClaim stays Pending or cannot be provisioned, its StorageClass "
        "does not exist, a volume cannot be attached or mounted, or a volume is full."
    ),
    RootCauseCategory.JOB_FAILURE: (
        "A Job failed or did not complete, such as after reaching its backoff limit or "
        "deadline, and no more specific category explains why."
    ),
    RootCauseCategory.SCALING_LIMIT: (
        "A workload cannot get the replicas or resources it needs, because an autoscaler is "
        "at its maximum replicas, a quota rejects pods, or no node has enough CPU or memory."
    ),
    RootCauseCategory.DEPENDENCY_FAILURE: (
        "The application starts, but a service it depends on, such as a database or an API, "
        "refuses connections, cannot be resolved, or has no ready endpoints."
    ),
    RootCauseCategory.PERMISSION_DENIED: (
        "A request is denied by RBAC, a missing ServiceAccount, an admission policy, a "
        "registry that rejects the credentials, or a cloud IAM policy."
    ),
    RootCauseCategory.NODE_PRESSURE: (
        "A node is not ready or is low on memory, disk, or process IDs, so its pods are "
        "evicted or cannot run."
    ),
    RootCauseCategory.UNKNOWN: "The available evidence does not identify a root cause.",
}


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Incident(BaseModel):
    """An Alertmanager alert normalized for investigation."""

    model_config = ConfigDict(extra="forbid")

    alert_name: str
    status: str = "firing"
    severity: str = "unknown"
    namespace: str | None = None
    pod: str | None = None
    container: str | None = None
    labels: dict[str, str] = {}
    annotations: dict[str, str] = {}
    starts_at: datetime | None = None
    fingerprint: str

    @property
    def subject(self) -> AlertSubject | None:
        """The object other than a pod that the alert is about, such as a Job or a node."""
        return find_subject(self.alert_name, self.namespace, self.pod, self.labels)

    @property
    def target(self) -> str:
        """A short description of the affected object, such as demo/web-1 or Job demo/backup."""
        subject = self.subject
        if subject is not None:
            return subject.describe()
        if self.namespace and self.pod:
            return f"{self.namespace}/{self.pod}"
        return self.namespace or "cluster"

    @property
    def target_container(self) -> str | None:
        """The container of the affected pod, or None when the alert is about another object.

        An alert about another object can carry the container label of the exporter of its
        metric, such as kube-state-metrics, which is not part of the affected object.
        """
        return None if self.subject is not None else self.container


class EvidenceRecord(BaseModel):
    """The rendered output of one tool, as given to the model."""

    source: str
    title: str
    content: str
    ok: bool = True
    # The typed tool result, kept for the evidence-based fallback report.
    result: Any = Field(default=None, exclude=True)


class ToolCallRecord(BaseModel):
    """A tool call that the model made during the investigation."""

    name: str
    arguments: dict[str, Any]
    output: str
    ok: bool = True


def _normalize_word(value: object) -> object:
    if isinstance(value, str):
        return re.sub(r"[\s-]+", "_", value.strip().lower())
    return value


class KeyEvidence(BaseModel):
    """One fact that supports the conclusion, and the tool it came from."""

    source: str
    detail: str


class SuggestedCommand(BaseModel):
    """A command for a human operator. The agent never executes it."""

    command: str
    purpose: str = ""
    executed: Literal[False] = False


class ReportDraft(BaseModel):
    """The part of the triage report that the model writes."""

    summary: str = Field(min_length=1)
    probable_root_cause: str = Field(min_length=1)
    root_cause_category: RootCauseCategory
    confidence: Confidence
    key_evidence: list[KeyEvidence] = []
    remediation_steps: list[str] = []
    suggested_commands: list[SuggestedCommand] = []

    @field_validator("root_cause_category", "confidence", mode="before")
    @classmethod
    def _normalize_enum(cls, value: object) -> object:
        return _normalize_word(value)

    @field_validator("key_evidence", mode="before")
    @classmethod
    def _evidence_from_strings(cls, value: object) -> object:
        if isinstance(value, list):
            return [
                {"source": "unspecified", "detail": item} if isinstance(item, str) else item
                for item in value
            ]
        return value

    @field_validator("suggested_commands", mode="before")
    @classmethod
    def _commands_from_strings(cls, value: object) -> object:
        if isinstance(value, list):
            return [{"command": item} if isinstance(item, str) else item for item in value]
        return value

    @field_validator("remediation_steps", mode="before")
    @classmethod
    def _steps_from_string(cls, value: object) -> object:
        return [value] if isinstance(value, str) else value


class ReportMetadata(BaseModel):
    """How the report was produced."""

    generated_by: Literal["llm", "fallback"]
    # Why the model did not write the report, set only for a fallback report.
    fallback_reason: str | None = None
    llm: str
    prompt_version: str
    iterations: int = 0
    tool_calls: int = 0
    stop_reason: str = ""
    report_attempts: int = 0
    duration_seconds: float = 0.0
    # Token counts are None when the provider does not report them.
    input_tokens: int | None = None
    output_tokens: int | None = None
    # Set by the webhook server, so that a notification can be matched to its log lines.
    investigation_id: str | None = None
    errors: list[str] = []


class TriageReport(ReportDraft):
    """The final triage report for one incident."""

    incident: Incident
    metadata: ReportMetadata
