"""The triage agent as a LangGraph graph: parse_alert, gather_evidence, investigate, report."""

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any, TypedDict

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.messages.tool import ToolCall
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph

from kube_triage_agent.agent.alert import parse_alert
from kube_triage_agent.agent.context import ToolContext
from kube_triage_agent.agent.deadline import DeadlineExceededError, call_with_deadline
from kube_triage_agent.agent.gather import gather_evidence
from kube_triage_agent.agent.models import (
    EvidenceRecord,
    Incident,
    ReportDraft,
    ReportMetadata,
    ToolCallRecord,
    TriageReport,
)
from kube_triage_agent.agent.report import (
    ReportParseError,
    connection_hint,
    fallback_report,
    format_categories,
    format_category_names,
    format_evidence,
    format_incident,
    is_connection_error,
    parse_report_draft,
    strip_reasoning,
)
from kube_triage_agent.agent.tools import build_tools
from kube_triage_agent.config import DEFAULT_MAX_TOOL_OUTPUT_CHARS
from kube_triage_agent.k8s import K8sClients
from kube_triage_agent.k8s.pods import DEFAULT_TAIL_LINES
from kube_triage_agent.llm import LLM
from kube_triage_agent.prometheus import PrometheusClient
from kube_triage_agent.prompts import PROMPT_VERSION, render_prompt
from kube_triage_agent.redact import DEFAULT_REDACTOR
from kube_triage_agent.tool_output import truncate_text

logger = logging.getLogger(__name__)

REPORT_ATTEMPTS = 2
MIN_TOOL_OUTPUT_CHARS = 300


class AgentState(TypedDict, total=False):
    alert: dict[str, Any]
    started_at: float
    incident: Incident
    evidence: list[EvidenceRecord]
    tool_calls: list[ToolCallRecord]
    findings: str
    iterations: int
    stop_reason: str
    errors: list[str]
    messages: list[BaseMessage]
    token_usage: dict[str, int]
    triage_report: TriageReport


@dataclass(frozen=True)
class AgentConfig:
    """Limits of one investigation."""

    max_iterations: int = 5
    time_budget_seconds: float = 300.0
    llm_timeout_seconds: float = 300.0
    max_tool_calls_per_turn: int = 5
    # Stop investigating when the conversation grows beyond this size, so that it stays
    # within the context window of the model.
    max_transcript_chars: int = 40_000
    max_tool_output_chars: int = DEFAULT_MAX_TOOL_OUTPUT_CHARS
    tail_lines: int = DEFAULT_TAIL_LINES


def _text(message: BaseMessage) -> str:
    return message.text if isinstance(message, AIMessage) else str(message.content)


def _transcript_chars(messages: list[BaseMessage]) -> int:
    return sum(len(_text(message)) for message in messages)


def _record_usage(step: str, reply: BaseMessage, totals: dict[str, int]) -> None:
    """Add the token counts of a reply to totals, when the provider reports them."""
    usage = reply.usage_metadata if isinstance(reply, AIMessage) else None
    if not usage:
        return
    for key in ("input_tokens", "output_tokens"):
        totals[key] = totals.get(key, 0) + usage[key]
    logger.info(
        "%s: %d input tokens, %d output tokens",
        step,
        usage["input_tokens"],
        usage["output_tokens"],
    )


class TriageAgent:
    """Investigates one alert and produces a TriageReport."""

    def __init__(
        self,
        llm: LLM,
        clients: K8sClients,
        *,
        prometheus: PrometheusClient | None = None,
        config: AgentConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.llm = llm
        self.clients = clients
        self.prometheus = prometheus
        self.config = config or AgentConfig()
        self.clock = clock
        self.graph = self._build_graph()

    def _build_graph(self) -> Any:
        graph = StateGraph(AgentState)
        graph.add_node("parse_alert", self.parse_alert)
        graph.add_node("gather_evidence", self.gather_evidence)
        graph.add_node("investigate", self.investigate)
        graph.add_node("report", self.report)
        graph.add_edge(START, "parse_alert")
        graph.add_edge("parse_alert", "gather_evidence")
        graph.add_edge("gather_evidence", "investigate")
        graph.add_edge("investigate", "report")
        graph.add_edge("report", END)
        return graph.compile()

    def run(self, alert: Mapping[str, Any]) -> TriageReport:
        """Investigate an Alertmanager alert and return the triage report."""
        final = self.graph.invoke({"alert": dict(alert), "started_at": self.clock()})
        report = final["triage_report"]
        assert isinstance(report, TriageReport)
        return report

    def _context(self, incident: Incident) -> ToolContext:
        return ToolContext(
            incident=incident,
            clients=self.clients,
            prometheus=self.prometheus,
            max_chars=self.config.max_tool_output_chars,
            tail_lines=self.config.tail_lines,
        )

    def _base_messages(self, state: AgentState) -> list[BaseMessage]:
        """The system prompt and the alert with its evidence, which start every conversation."""
        return [
            SystemMessage(render_prompt("system", categories=format_categories())),
            HumanMessage(
                render_prompt(
                    "investigate",
                    incident=format_incident(state["incident"]),
                    evidence=format_evidence(state.get("evidence", [])),
                )
            ),
        ]

    def parse_alert(self, state: AgentState) -> AgentState:
        """Normalize the Alertmanager alert into an Incident."""
        incident = parse_alert(state["alert"])
        logger.info("Investigating %s on %s", incident.alert_name, incident.target)
        return {"incident": incident}

    def gather_evidence(self, state: AgentState) -> AgentState:
        """Call the tools that apply to the alert type, without the model."""
        evidence = gather_evidence(self._context(state["incident"]))
        logger.info(
            "Gathered %d evidence records: %s",
            len(evidence),
            ", ".join(record.source for record in evidence) or "none",
        )
        return {"evidence": evidence}

    def investigate(self, state: AgentState) -> AgentState:
        """Let the model call read-only tools, within iteration and time limits."""
        incident = state["incident"]
        context = self._context(incident)
        tools = build_tools(context)
        tools_by_name = {tool.name: tool for tool in tools}
        model = self.llm.model.bind_tools(tools)
        messages = self._base_messages(state)
        records: list[ToolCallRecord] = []
        errors = list(state.get("errors", []))
        token_usage = dict(state.get("token_usage", {}))
        findings = ""
        iterations = 0
        stop_reason = "max_iterations"
        deadline = self.clock() + self.config.time_budget_seconds

        while iterations < self.config.max_iterations:
            if _transcript_chars(messages) > self.config.max_transcript_chars:
                stop_reason = "context_limit"
                break
            remaining = deadline - self.clock()
            if remaining <= 0:
                stop_reason = "time_limit"
                break
            try:
                reply = call_with_deadline(
                    partial(model.ainvoke, list(messages)),
                    min(remaining, self.config.llm_timeout_seconds),
                )
            except DeadlineExceededError:
                stop_reason = "time_limit"
                errors.append("investigate: the model did not answer within the time budget")
                break
            except Exception as error:
                stop_reason = "model_error"
                errors.append(f"investigate: {type(error).__name__}: {error}")
                break
            iterations += 1
            _record_usage("investigate", reply, token_usage)
            messages.append(reply)
            tool_calls = reply.tool_calls if isinstance(reply, AIMessage) else []
            if not tool_calls:
                findings = strip_reasoning(_text(reply))
                stop_reason = "model_finished"
                break
            for index, call in enumerate(tool_calls):
                record = self._run_tool(tools_by_name, call, index)
                # Shorten the result to the room left in the conversation, so that the
                # conversation never outgrows the context window of the model.
                room = self.config.max_transcript_chars - _transcript_chars(messages)
                if len(record.output) > room:
                    shortened = truncate_text(record.output, max(room, MIN_TOOL_OUTPUT_CHARS))
                    record = record.model_copy(update={"output": shortened})
                records.append(record)
                messages.append(
                    ToolMessage(
                        content=record.output, tool_call_id=call.get("id") or f"call-{index}"
                    )
                )

        logger.info(
            "Investigation stopped after %d iterations and %d tool calls: %s",
            iterations,
            len(records),
            stop_reason,
        )
        return {
            "tool_calls": records,
            "findings": findings,
            "iterations": iterations,
            "stop_reason": stop_reason,
            "errors": errors,
            "messages": messages,
            "token_usage": token_usage,
        }

    def _run_tool(self, tools: dict[str, BaseTool], call: ToolCall, index: int) -> ToolCallRecord:
        name = call["name"]
        arguments = dict(call.get("args") or {})
        if index >= self.config.max_tool_calls_per_turn:
            output = (
                f"Skipped: at most {self.config.max_tool_calls_per_turn} tool calls are allowed "
                "per turn."
            )
            return ToolCallRecord(name=name, arguments=arguments, output=output, ok=False)
        tool = tools.get(name)
        if tool is None:
            output = f"Unknown tool {name}. Available tools: {', '.join(sorted(tools))}."
            return ToolCallRecord(name=name, arguments=arguments, output=output, ok=False)
        try:
            output = str(tool.invoke(arguments))
        except Exception as error:
            output = f"The tool call failed: {type(error).__name__}: {error}"
            return ToolCallRecord(name=name, arguments=arguments, output=output, ok=False)
        return ToolCallRecord(name=name, arguments=arguments, output=output)

    def report(self, state: AgentState) -> AgentState:
        """Ask the model for the structured report, retry once, then fall back."""
        incident = state["incident"]
        evidence = state.get("evidence", [])
        errors = list(state.get("errors", []))
        token_usage = dict(state.get("token_usage", {}))
        # Continue the investigation conversation, so that a local model can reuse what it
        # has already read instead of processing the evidence again. The tools stay bound
        # because they are part of the prompt prefix, but the prompt asks for no tool calls.
        messages = list(state.get("messages") or self._base_messages(state))
        messages.append(HumanMessage(render_prompt("report", categories=format_category_names())))
        model = self.llm.model.bind_tools(build_tools(self._context(incident)))

        draft: ReportDraft | None = None
        attempts = 0
        failure = "the model returned no valid report"
        model_error: BaseException | None = None
        while attempts < REPORT_ATTEMPTS:
            attempts += 1
            try:
                reply = call_with_deadline(
                    partial(model.ainvoke, list(messages)),
                    self.config.llm_timeout_seconds,
                )
            except Exception as error:
                model_error = error
                failure = f"the model call failed: {type(error).__name__}"
                errors.append(f"report attempt {attempts}: {type(error).__name__}: {error}")
                break
            _record_usage("report", reply, token_usage)
            try:
                draft = parse_report_draft(_text(reply))
                break
            except ReportParseError as error:
                failure = "the model reply could not be parsed twice"
                problem = str(error)
                tool_calls = reply.tool_calls if isinstance(reply, AIMessage) else []
                if tool_calls:
                    problem = "the reply called a tool instead of returning the report."
                errors.append(f"report attempt {attempts}: {problem}")
                messages.append(reply)
                # Every tool call needs a result before the conversation can continue.
                messages += [
                    ToolMessage(
                        content="Tool calls are not allowed while writing the report.",
                        tool_call_id=call.get("id") or f"report-call-{index}",
                    )
                    for index, call in enumerate(tool_calls)
                ]
                messages.append(HumanMessage(render_prompt("report_retry", error=problem)))

        generated_by = "llm"
        if draft is None:
            generated_by = "fallback"
            hint = None
            if model_error is not None and is_connection_error(model_error):
                hint = connection_hint(self.llm.provider, self.llm.base_url)
            draft = fallback_report(incident, evidence, failure, hint=hint)

        # The fallback report, the alert, and error messages hold text that never passed
        # through the tool output redaction, so they are redacted here. The numeric
        # metadata is left out, because key based redaction would hide the token counts.
        draft = ReportDraft.model_validate(
            DEFAULT_REDACTOR.redact_data(draft.model_dump(mode="json"))
        )
        incident = Incident.model_validate(
            DEFAULT_REDACTOR.redact_data(incident.model_dump(mode="json"))
        )
        errors = [DEFAULT_REDACTOR.redact(error) for error in errors]
        metadata = ReportMetadata(
            generated_by=generated_by,
            fallback_reason=failure if generated_by == "fallback" else None,
            llm=self.llm.description,
            prompt_version=PROMPT_VERSION,
            iterations=state.get("iterations", 0),
            tool_calls=len(state.get("tool_calls", [])),
            stop_reason=state.get("stop_reason", ""),
            report_attempts=attempts,
            duration_seconds=round(self.clock() - state.get("started_at", self.clock()), 1),
            input_tokens=token_usage.get("input_tokens"),
            output_tokens=token_usage.get("output_tokens"),
            errors=errors,
        )
        report = TriageReport(**draft.model_dump(), incident=incident, metadata=metadata)
        return {"triage_report": report, "errors": errors}
