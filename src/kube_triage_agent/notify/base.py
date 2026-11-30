"""The notifier interface and the settings that select notifiers."""

from abc import ABC, abstractmethod
from typing import Annotated, ClassVar, Self

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from kube_triage_agent.agent.models import TriageReport


class NotificationError(RuntimeError):
    """A notification could not be delivered."""


class NotifierConfigError(ValueError):
    """The configured notifiers cannot be used."""


class NotifierSettings(BaseSettings):
    """Notifier settings, read from the NOTIFIERS and SLACK_WEBHOOK_URL variables."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    notifiers: Annotated[list[str], NoDecode] = ["console"]
    slack_webhook_url: SecretStr | None = None

    @field_validator("notifiers", mode="before")
    @classmethod
    def _split_names(cls, value: object) -> object:
        if isinstance(value, str):
            names = [name.strip().lower() for name in value.split(",") if name.strip()]
            return names or ["console"]
        return value

    @field_validator("slack_webhook_url", mode="before")
    @classmethod
    def _empty_string_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


class Notifier(ABC):
    """Delivers a triage report to one destination.

    To add a notifier, subclass Notifier, set its name, implement from_settings and send,
    and add the class to NOTIFIER_CLASSES in kube_triage_agent.notify.
    """

    name: ClassVar[str]

    @classmethod
    @abstractmethod
    def from_settings(cls, settings: NotifierSettings) -> Self:
        """Build the notifier, or raise NotifierConfigError when a setting is missing."""

    @abstractmethod
    def send(self, report: TriageReport) -> None:
        """Deliver the report. Raise NotificationError when the delivery fails."""

    def close(self) -> None:  # noqa: B027
        """Release resources such as HTTP connections. The default does nothing."""
