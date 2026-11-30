"""LLM settings read from LLM_ environment variables."""

from enum import StrEnum

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class LLMProviderName(StrEnum):
    OLLAMA = "ollama"
    BEDROCK = "bedrock"
    ANTHROPIC = "anthropic"
    OPENAI = "openai"
    FAKE = "fake"


DEFAULT_MODELS = {
    LLMProviderName.OLLAMA: "qwen3:8b",
    # Claude models on Bedrock are called through an inference profile, not by model ID.
    # The us. prefix works only from a US region. Claude Haiku 4.5 is the default because
    # the newest Claude models often have a tokens-per-minute quota of zero on new AWS
    # accounts. The AWS deployment uses the same default.
    LLMProviderName.BEDROCK: "us.anthropic.claude-haiku-4-5-20251001-v1:0",
    LLMProviderName.ANTHROPIC: "claude-opus-5-5",
    LLMProviderName.FAKE: "fake",
}
DEFAULT_OLLAMA_URL = "http://localhost:11434"

# Tokens of the context window kept free for tool definitions, the report instruction,
# and the reply of the model.
RESERVED_TOKENS = 3072
MIN_CONVERSATION_CHARS = 4000
HOSTED_MAX_CONVERSATION_CHARS = 40_000


class LLMSettings(BaseSettings):
    """Settings for the language model. Every field is read from an LLM_ variable."""

    model_config = SettingsConfigDict(env_prefix="LLM_", env_file=".env", extra="ignore")

    provider: LLMProviderName = LLMProviderName.OLLAMA
    model: str | None = None
    base_url: str | None = None
    region: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    thinking: bool = False
    timeout_seconds: float = Field(default=300.0, gt=0)
    max_tokens: int | None = Field(default=None, gt=0)
    context_window: int = Field(default=8192, ge=4096)
    api_key: SecretStr | None = None

    @field_validator("model", "base_url", "region", "api_key", "temperature", mode="before")
    @classmethod
    def _empty_string_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    def max_conversation_chars(self) -> int:
        """Return how large the investigation conversation may grow, in characters.

        For Ollama the limit follows the context window. It reserves room for the tool
        definitions, the report instruction, and the reply, and assumes about three
        characters per token. Hosted models have much larger context windows.
        """
        if self.provider is not LLMProviderName.OLLAMA:
            return HOSTED_MAX_CONVERSATION_CHARS
        return max(MIN_CONVERSATION_CHARS, (self.context_window - RESERVED_TOKENS) * 3)

    def model_name(self) -> str:
        """Return the configured model, or the default model of the provider."""
        if self.model:
            return self.model
        default = DEFAULT_MODELS.get(self.provider)
        if default is None:
            raise ValueError(f"LLM_MODEL is required for the {self.provider.value} provider.")
        return default
