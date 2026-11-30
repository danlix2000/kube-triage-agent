"""Tests for the LLM provider abstraction and the fake provider."""

import builtins
import json
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import ValidationError

from kube_triage_agent.llm import (
    FakeChatModel,
    FakeScript,
    LLMConfigError,
    LLMProviderName,
    LLMSettings,
    create_llm,
)
from kube_triage_agent.llm.settings import default_timeout_seconds

LLM_VARIABLES = (
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_BASE_URL",
    "LLM_REGION",
    "LLM_TEMPERATURE",
    "LLM_THINKING",
    "LLM_TIMEOUT_SECONDS",
    "LLM_MAX_TOKENS",
    "LLM_CONTEXT_WINDOW",
    "LLM_API_KEY",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in LLM_VARIABLES:
        monkeypatch.delenv(name, raising=False)


def settings(**values: Any) -> LLMSettings:
    return LLMSettings(_env_file=None, **values)


def test_ollama_is_the_default_provider_with_qwen3_8b_and_thinking_off() -> None:
    llm = create_llm(settings())

    assert llm.provider is LLMProviderName.OLLAMA
    assert llm.model_name == "qwen3:8b"
    assert llm.description == "ollama/qwen3:8b"
    model: Any = llm.model
    assert model.reasoning is False
    assert model.base_url == "http://localhost:11434"
    assert model.num_ctx == 8192
    assert model.num_predict == 4096
    assert model.temperature is None
    # A local model on a CPU can need minutes for one request.
    assert model.client_kwargs == {"timeout": 900.0}


def test_the_llm_names_its_endpoint_for_error_messages() -> None:
    assert create_llm(settings()).base_url == "http://localhost:11434"
    assert create_llm(settings(base_url="http://ollama.ollama.svc:11434")).base_url == (
        "http://ollama.ollama.svc:11434"
    )
    assert create_llm(settings(provider=LLMProviderName.FAKE)).base_url is None


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        (LLMProviderName.OLLAMA, 900.0),
        (LLMProviderName.BEDROCK, 300.0),
        (LLMProviderName.ANTHROPIC, 300.0),
        (LLMProviderName.OPENAI, 300.0),
        (LLMProviderName.FAKE, 300.0),
    ],
)
def test_request_timeouts_depend_on_the_provider(
    provider: LLMProviderName, expected: float
) -> None:
    assert settings(provider=provider).request_timeout_seconds() == expected
    assert default_timeout_seconds(provider) == expected
    assert settings(provider=provider, timeout_seconds=42).request_timeout_seconds() == 42


def test_an_empty_timeout_uses_the_default_of_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "")

    assert LLMSettings(_env_file=None).request_timeout_seconds() == 900.0


def test_settings_come_from_llm_environment_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("LLM_MODEL", "qwen3:4b")
    monkeypatch.setenv("LLM_BASE_URL", "http://ollama.local:11434")
    monkeypatch.setenv("LLM_TEMPERATURE", "0.7")
    monkeypatch.setenv("LLM_THINKING", "true")
    monkeypatch.setenv("LLM_TIMEOUT_SECONDS", "60")
    monkeypatch.setenv("LLM_CONTEXT_WINDOW", "16384")

    llm = create_llm(LLMSettings(_env_file=None))

    model: Any = llm.model
    assert llm.model_name == "qwen3:4b"
    assert model.base_url == "http://ollama.local:11434"
    assert model.temperature == 0.7
    assert model.reasoning is True
    assert model.num_ctx == 16384
    assert model.client_kwargs == {"timeout": 60.0}


def test_ollama_request_disables_thinking_and_sets_the_context_window() -> None:
    model: Any = create_llm(settings()).model

    # _chat_params builds the body of the request to the Ollama /api/chat endpoint.
    request = model._chat_params([HumanMessage("hi")])

    assert request["think"] is False
    assert request["options"]["num_ctx"] == 8192


def test_ollama_request_enables_thinking_when_configured() -> None:
    model: Any = create_llm(settings(thinking=True, context_window=16384)).model

    request = model._chat_params([HumanMessage("hi")])

    assert request["think"] is True
    assert request["options"]["num_ctx"] == 16384


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ({}, (8192 - 3072) * 3),
        ({"context_window": 16384}, (16384 - 3072) * 3),
        ({"context_window": 4096}, 4000),
        ({"provider": "anthropic"}, 40_000),
    ],
)
def test_conversation_limit_follows_the_ollama_context_window(
    values: dict[str, Any], expected: int
) -> None:
    assert settings(**values).max_conversation_chars() == expected


def test_anthropic_provider_defaults_to_claude_opus_without_sampling_parameters() -> None:
    llm = create_llm(settings(provider="anthropic", api_key="test-key"))

    model: Any = llm.model
    assert llm.model_name == "claude-opus-5-5"
    assert type(model).__name__ == "ChatAnthropic"
    assert model.temperature is None
    assert model.max_tokens == 16000
    assert model.default_request_timeout == 300.0


def test_bedrock_provider_uses_the_region_and_the_haiku_inference_profile() -> None:
    llm = create_llm(settings(provider="bedrock", region="us-east-1"))

    model: Any = llm.model
    assert type(model).__name__ == "ChatBedrockConverse"
    assert model.model_id == "us.anthropic.claude-haiku-4-5-20251001-v1:0"
    assert model.region_name == "us-east-1"
    assert model.temperature is None


def test_openai_provider_needs_a_model_and_uses_the_base_url() -> None:
    with pytest.raises(LLMConfigError, match="LLM_MODEL is required"):
        create_llm(settings(provider="openai"))

    llm = create_llm(
        settings(
            provider="openai",
            model="llama-3.3-70b",
            base_url="http://vllm:8000/v1",
            api_key="unused",
            temperature=0,
        )
    )

    model: Any = llm.model
    assert type(model).__name__ == "ChatOpenAI"
    assert model.model_name == "llama-3.3-70b"
    assert model.openai_api_base == "http://vllm:8000/v1"
    assert model.temperature == 0


def test_missing_optional_dependency_gives_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def failing_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("langchain_anthropic"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", failing_import)

    with pytest.raises(LLMConfigError, match=r"kube-triage-agent\[anthropic\]"):
        create_llm(settings(provider="anthropic"))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("LLM_PROVIDER", "gemini"),
        ("LLM_TEMPERATURE", "5"),
        ("LLM_TIMEOUT_SECONDS", "0"),
        ("LLM_CONTEXT_WINDOW", "2048"),
    ],
)
def test_invalid_settings_are_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        LLMSettings(_env_file=None)


def test_fake_provider_is_deterministic() -> None:
    llm = create_llm(settings(provider="fake"))

    first = llm.model.invoke([HumanMessage("Write the triage report.")])
    second = llm.model.invoke([HumanMessage("Write the triage report.")])

    assert first.content == second.content
    assert json.loads(str(first.content))["root_cause_category"] == "unknown"


def test_fake_model_answers_investigation_requests_without_tool_calls() -> None:
    model = FakeChatModel()

    reply = model.bind_tools([]).invoke([HumanMessage("Investigate this alert.")])

    assert isinstance(reply, AIMessage)
    assert reply.tool_calls == []
    assert "No further tool calls" in reply.text


def test_fake_model_replays_its_script_and_records_prompts() -> None:
    script = FakeScript(
        [
            AIMessage(content="", tool_calls=[{"name": "get_pod_logs", "args": {}, "id": "1"}]),
            lambda messages: f"seen {len(messages)} messages",
        ]
    )
    model = FakeChatModel(script=script)
    with_tools = model.bind_tools([])

    first = with_tools.invoke([HumanMessage("one")])
    second = model.invoke([HumanMessage("one"), HumanMessage("two")])

    assert isinstance(first, AIMessage)
    assert first.tool_calls[0]["name"] == "get_pod_logs"
    assert second.content == "seen 2 messages"
    assert len(script.prompts) == 2
    assert script.tools_bound == [[]]
