"""Construction of a LangChain chat model for the configured provider."""

from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel

from kube_triage_agent.llm.fake import FakeChatModel
from kube_triage_agent.llm.settings import DEFAULT_OLLAMA_URL, LLMProviderName, LLMSettings

# Output limits used when LLM_MAX_TOKENS is unset. Local models get a lower limit so
# that a model stuck in a repetition loop cannot run for a long time on a CPU.
DEFAULT_MAX_TOKENS = {
    LLMProviderName.OLLAMA: 4096,
    LLMProviderName.OPENAI: 4096,
    LLMProviderName.ANTHROPIC: 16000,
    LLMProviderName.BEDROCK: 16000,
}

_EXTRAS = {
    LLMProviderName.ANTHROPIC: "anthropic",
    LLMProviderName.BEDROCK: "bedrock",
    LLMProviderName.OPENAI: "openai",
}


class LLMConfigError(RuntimeError):
    """The configured LLM provider cannot be used."""


@dataclass(frozen=True)
class LLM:
    """A chat model and a description of where it comes from."""

    model: BaseChatModel
    provider: LLMProviderName
    model_name: str
    # Base URL of the model API, when it is known. Error messages name it.
    base_url: str | None = None

    @property
    def description(self) -> str:
        return f"{self.provider.value}/{self.model_name}"


def create_llm(settings: LLMSettings) -> LLM:
    """Build the chat model for LLM_PROVIDER."""
    try:
        model_name = settings.model_name()
    except ValueError as error:
        raise LLMConfigError(str(error)) from error

    provider = settings.provider
    max_tokens = settings.max_tokens or DEFAULT_MAX_TOKENS.get(provider)
    try:
        if provider is LLMProviderName.FAKE:
            model: BaseChatModel = FakeChatModel()
        elif provider is LLMProviderName.OLLAMA:
            model = _ollama(settings, model_name, max_tokens)
        elif provider is LLMProviderName.ANTHROPIC:
            model = _anthropic(settings, model_name, max_tokens)
        elif provider is LLMProviderName.BEDROCK:
            model = _bedrock(settings, model_name, max_tokens)
        else:
            model = _openai(settings, model_name, max_tokens)
    except ImportError as error:
        extra = _EXTRAS.get(provider, provider.value)
        raise LLMConfigError(
            f"The {provider.value} provider needs an optional dependency. "
            f"Install it with: uv sync --extra {extra}, "
            f'or pip install "kube-triage-agent[{extra}]".'
        ) from error
    base_url = settings.base_url
    if provider is LLMProviderName.OLLAMA:
        base_url = base_url or DEFAULT_OLLAMA_URL
    return LLM(model=model, provider=provider, model_name=model_name, base_url=base_url)


def _optional(**values: Any) -> dict[str, Any]:
    """Drop unset values so that each client keeps its own default."""
    return {key: value for key, value in values.items() if value is not None}


def _ollama(settings: LLMSettings, model_name: str, max_tokens: int | None) -> BaseChatModel:
    from langchain_ollama import ChatOllama

    return ChatOllama(
        model=model_name,
        base_url=settings.base_url or DEFAULT_OLLAMA_URL,
        # Thinking is off by default, which keeps CPU-only machines fast.
        reasoning=settings.thinking,
        num_ctx=settings.context_window,
        num_predict=max_tokens,
        client_kwargs={"timeout": settings.request_timeout_seconds()},
        **_optional(temperature=settings.temperature),
    )


def _anthropic(settings: LLMSettings, model_name: str, max_tokens: int | None) -> BaseChatModel:
    from langchain_anthropic import ChatAnthropic

    # Temperature is sent only when it is set, because current Claude models reject
    # sampling parameters.
    return ChatAnthropic(
        model_name=model_name,
        max_tokens_to_sample=max_tokens or 16000,
        timeout=settings.request_timeout_seconds(),
        max_retries=2,
        **_optional(
            api_key=settings.api_key,
            base_url=settings.base_url,
            temperature=settings.temperature,
        ),
    )


def _bedrock(settings: LLMSettings, model_name: str, max_tokens: int | None) -> BaseChatModel:
    from botocore.config import Config
    from langchain_aws import ChatBedrockConverse

    return ChatBedrockConverse(
        model_id=model_name,
        max_tokens=max_tokens,
        config=Config(
            connect_timeout=10,
            read_timeout=settings.request_timeout_seconds(),
            retries={"max_attempts": 2, "mode": "standard"},
        ),
        **_optional(
            region_name=settings.region,
            endpoint_url=settings.base_url,
            temperature=settings.temperature,
        ),
    )


def _openai(settings: LLMSettings, model_name: str, max_tokens: int | None) -> BaseChatModel:
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=model_name,
        timeout=settings.request_timeout_seconds(),
        max_retries=2,
        max_completion_tokens=max_tokens,
        **_optional(
            api_key=settings.api_key,
            base_url=settings.base_url,
            temperature=settings.temperature,
        ),
    )
