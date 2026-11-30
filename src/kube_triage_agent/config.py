"""Configuration loaded from environment variables."""

from enum import StrEnum

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_MAX_TOOL_OUTPUT_CHARS = 8000


class KubeConfigMode(StrEnum):
    """How the agent finds credentials for the Kubernetes API."""

    AUTO = "auto"
    IN_CLUSTER = "in_cluster"
    KUBECONFIG = "kubeconfig"


class Settings(BaseSettings):
    """Agent settings. Every field is read from a KUBE_TRIAGE_ environment variable."""

    model_config = SettingsConfigDict(env_prefix="KUBE_TRIAGE_", env_file=".env", extra="ignore")

    kube_config_mode: KubeConfigMode = KubeConfigMode.AUTO
    kube_context: str | None = None
    k8s_timeout_seconds: float = Field(default=10.0, gt=0, le=300)
    prometheus_url: str | None = None
    prometheus_timeout_seconds: float = Field(default=10.0, gt=0, le=300)
    max_tool_output_chars: int = Field(default=DEFAULT_MAX_TOOL_OUTPUT_CHARS, ge=500)
    agent_max_iterations: int = Field(default=5, ge=1, le=20)
    # Empty uses the default of the LLM provider, as default_timeout_seconds returns it.
    agent_timeout_seconds: float | None = Field(default=None, gt=0, le=3600)
    server_host: str = "127.0.0.1"
    server_port: int = Field(default=8080, ge=1, le=65535)
    dedup_cooldown_minutes: float = Field(default=30.0, ge=0)
    max_concurrent_investigations: int = Field(default=2, ge=1, le=32)

    @field_validator("kube_context", "prometheus_url", "agent_timeout_seconds", mode="before")
    @classmethod
    def _empty_string_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("prometheus_url")
    @classmethod
    def _check_prometheus_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return value.rstrip("/")
