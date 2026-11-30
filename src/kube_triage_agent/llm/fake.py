"""A deterministic chat model for tests and CI."""

import inspect
import json
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from pydantic import ConfigDict, Field

# A scripted response: a message, plain text, or a function of the prompt messages. An
# async function runs only when the model is awaited, which lets a test hold a call open
# until it is cancelled. Functions must not block, because the agent awaits the model on
# its event loop.
FakeResponse = (
    AIMessage
    | str
    | Callable[[list[BaseMessage]], AIMessage | str]
    | Callable[[list[BaseMessage]], Awaitable[AIMessage | str]]
)

REPORT_REQUEST_MARKER = "triage report"
DEFAULT_FINDINGS = "The gathered evidence is sufficient. No further tool calls are needed."
DEFAULT_REPORT = {
    "summary": "Report produced by the fake LLM provider, which does not analyze evidence.",
    "probable_root_cause": "Unknown. The fake provider returns a fixed report.",
    "root_cause_category": "unknown",
    "confidence": "low",
    "key_evidence": [],
    "remediation_steps": ["Configure a real LLM provider to analyze the evidence."],
    "suggested_commands": [],
}


def _asks_for_report(messages: list[BaseMessage]) -> bool:
    """Whether the last message asks for the triage report rather than an investigation."""
    return bool(messages) and REPORT_REQUEST_MARKER in str(messages[-1].content).lower()


class FakeScript:
    """Scripted responses and recorded prompts, shared by every copy of a fake model."""

    def __init__(self, responses: Sequence[FakeResponse] = ()) -> None:
        self.responses: deque[FakeResponse] = deque(responses)
        self.prompts: list[list[BaseMessage]] = []
        self.tools_bound: list[list[str]] = []


class FakeChatModel(BaseChatModel):
    """Returns scripted responses in order, then deterministic defaults.

    Without a script, a request for the triage report gets a fixed, valid report in JSON,
    and any other request gets an answer that no tool calls are needed.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    script: FakeScript = Field(default_factory=FakeScript)
    tool_names: tuple[str, ...] = ()
    tools_bound: bool = False

    @property
    def _llm_type(self) -> str:
        return "fake"

    def bind_tools(
        self, tools: Sequence[Any], *, tool_choice: str | None = None, **kwargs: Any
    ) -> Runnable[LanguageModelInput, AIMessage]:
        names = tuple(getattr(tool, "name", str(tool)) for tool in tools)
        self.script.tools_bound.append(list(names))
        return self.model_copy(update={"tool_names": names, "tools_bound": True})

    def _next_response(self, messages: list[BaseMessage]) -> Any:
        """Record the prompt and return the next scripted response or a default."""
        self.script.prompts.append(list(messages))
        if self.script.responses:
            response = self.script.responses.popleft()
            return response(messages) if callable(response) else response
        if _asks_for_report(messages):
            return json.dumps(DEFAULT_REPORT)
        return DEFAULT_FINDINGS

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        response = self._next_response(messages)
        if inspect.isawaitable(response):
            raise TypeError("An async scripted response needs ainvoke.")
        return _result(response)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        response = self._next_response(messages)
        if inspect.isawaitable(response):
            response = await response
        return _result(response)


def _result(response: AIMessage | str) -> ChatResult:
    message = AIMessage(content=response) if isinstance(response, str) else response
    return ChatResult(generations=[ChatGeneration(message=message)])
