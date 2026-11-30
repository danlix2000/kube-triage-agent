"""LLM provider abstraction selected by the LLM_PROVIDER environment variable."""

from kube_triage_agent.llm.fake import FakeChatModel, FakeScript
from kube_triage_agent.llm.providers import LLM, LLMConfigError, create_llm
from kube_triage_agent.llm.settings import LLMProviderName, LLMSettings

__all__ = [
    "LLM",
    "FakeChatModel",
    "FakeScript",
    "LLMConfigError",
    "LLMProviderName",
    "LLMSettings",
    "create_llm",
]
