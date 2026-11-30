"""Shared context for the evidence tools of one investigation."""

from dataclasses import dataclass

from pydantic import BaseModel

from kube_triage_agent.agent.models import EvidenceRecord, Incident
from kube_triage_agent.config import DEFAULT_MAX_TOOL_OUTPUT_CHARS
from kube_triage_agent.k8s import K8sClients
from kube_triage_agent.k8s.pods import DEFAULT_TAIL_LINES
from kube_triage_agent.prometheus import PrometheusClient
from kube_triage_agent.results import ToolError
from kube_triage_agent.tool_output import render_tool_output


@dataclass(frozen=True)
class ToolContext:
    """The incident under investigation and the clients its tools use."""

    incident: Incident
    clients: K8sClients
    prometheus: PrometheusClient | None = None
    max_chars: int = DEFAULT_MAX_TOOL_OUTPUT_CHARS
    tail_lines: int = DEFAULT_TAIL_LINES

    def render(self, result: BaseModel) -> str:
        """Render a tool result for the model, redacted and truncated."""
        return render_tool_output(result, max_chars=self.max_chars)

    def record(self, source: str, title: str, result: BaseModel) -> EvidenceRecord:
        return EvidenceRecord(
            source=source,
            title=title,
            content=self.render(result),
            ok=not isinstance(result, ToolError),
            result=result,
        )
