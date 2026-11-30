"""Data models of the triage agent: the incident, the evidence, and the report."""

import re
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RootCauseCategory(StrEnum):
    """Root cause categories. A test keeps them in sync with scenarios/categories.yaml."""

    MISSING_CONFIG = "missing_config"
    INVALID_CONFIG = "invalid_config"
    OOM = "oom"
    IMAGE_NOT_FOUND = "image_not_found"
    PROBE_MISCONFIGURATION = "probe_misconfiguration"
    UNKNOWN = "unknown"


CATEGORY_DESCRIPTIONS = {
    RootCauseCategory.MISSING_CONFIG: (
        "A required environment variable, ConfigMap key, or configuration file is missing."
    ),
    RootCauseCategory.INVALID_CONFIG: (
        "Configuration is present but holds a value that the application rejects."
    ),
    RootCauseCategory.OOM: (
        "A container used more memory than its limit and was killed by the kernel."
    ),
    RootCauseCategory.IMAGE_NOT_FOUND: "The container image or tag does not exist in the registry.",
    RootCauseCategory.PROBE_MISCONFIGURATION: (
        "A liveness, readiness, or startup probe checks the wrong port, path, or command."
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
    def target(self) -> str:
        """A short description of the affected object, such as demo/web-1."""
        if self.namespace and self.pod:
            return f"{self.namespace}/{self.pod}"
        return self.namespace or "cluster"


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
