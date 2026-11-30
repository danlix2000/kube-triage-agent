"""Tests for settings loaded from environment variables."""

import pytest
from pydantic import ValidationError

from kube_triage_agent.config import DEFAULT_MAX_TOOL_OUTPUT_CHARS, KubeConfigMode, Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "KUBE_TRIAGE_KUBE_CONFIG_MODE",
        "KUBE_TRIAGE_KUBE_CONTEXT",
        "KUBE_TRIAGE_K8S_TIMEOUT_SECONDS",
        "KUBE_TRIAGE_PROMETHEUS_URL",
        "KUBE_TRIAGE_PROMETHEUS_TIMEOUT_SECONDS",
        "KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS",
        "KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)


def test_defaults() -> None:
    settings = Settings(_env_file=None)

    assert settings.kube_config_mode is KubeConfigMode.AUTO
    assert settings.kube_context is None
    assert settings.k8s_timeout_seconds == 10
    assert settings.prometheus_url is None
    assert settings.max_tool_output_chars == DEFAULT_MAX_TOOL_OUTPUT_CHARS
    # The time budget of the investigation defaults to the default of the LLM provider.
    assert settings.agent_timeout_seconds is None


def test_an_empty_agent_timeout_uses_the_default_of_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS", "")

    assert Settings(_env_file=None).agent_timeout_seconds is None


def test_values_come_from_prefixed_environment_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KUBE_TRIAGE_KUBE_CONFIG_MODE", "kubeconfig")
    monkeypatch.setenv("KUBE_TRIAGE_KUBE_CONTEXT", "kind-kube-triage")
    monkeypatch.setenv("KUBE_TRIAGE_K8S_TIMEOUT_SECONDS", "3.5")
    monkeypatch.setenv("KUBE_TRIAGE_PROMETHEUS_URL", "http://localhost:9090/")
    monkeypatch.setenv("KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS", "2000")

    settings = Settings(_env_file=None)

    assert settings.kube_config_mode is KubeConfigMode.KUBECONFIG
    assert settings.kube_context == "kind-kube-triage"
    assert settings.k8s_timeout_seconds == 3.5
    assert settings.prometheus_url == "http://localhost:9090"
    assert settings.max_tool_output_chars == 2000


def test_empty_values_are_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBE_TRIAGE_PROMETHEUS_URL", "")
    monkeypatch.setenv("KUBE_TRIAGE_KUBE_CONTEXT", " ")

    settings = Settings(_env_file=None)

    assert settings.prometheus_url is None
    assert settings.kube_context is None


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("KUBE_TRIAGE_PROMETHEUS_URL", "localhost:9090"),
        ("KUBE_TRIAGE_K8S_TIMEOUT_SECONDS", "0"),
        ("KUBE_TRIAGE_MAX_TOOL_OUTPUT_CHARS", "10"),
        ("KUBE_TRIAGE_KUBE_CONFIG_MODE", "magic"),
    ],
)
def test_invalid_values_are_rejected(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        Settings(_env_file=None)
