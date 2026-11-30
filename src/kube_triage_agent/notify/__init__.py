"""Notifiers that deliver triage reports, selected by the NOTIFIERS environment variable."""

from kube_triage_agent.notify.base import (
    NotificationError,
    Notifier,
    NotifierConfigError,
    NotifierSettings,
)
from kube_triage_agent.notify.console import ConsoleNotifier
from kube_triage_agent.notify.slack import SlackNotifier

# Every notifier that NOTIFIERS can name. A new notifier only needs an entry here.
NOTIFIER_CLASSES: dict[str, type[Notifier]] = {
    notifier.name: notifier for notifier in (ConsoleNotifier, SlackNotifier)
}


def create_notifiers(settings: NotifierSettings) -> list[Notifier]:
    """Build the notifiers named in NOTIFIERS, in order and without repetitions."""
    names = list(dict.fromkeys(settings.notifiers))
    unknown = [name for name in names if name not in NOTIFIER_CLASSES]
    if unknown:
        raise NotifierConfigError(
            f"Unknown notifier {', '.join(unknown)} in NOTIFIERS. "
            f"Available notifiers: {', '.join(NOTIFIER_CLASSES)}."
        )
    return [NOTIFIER_CLASSES[name].from_settings(settings) for name in names]


__all__ = [
    "NOTIFIER_CLASSES",
    "ConsoleNotifier",
    "NotificationError",
    "Notifier",
    "NotifierConfigError",
    "NotifierSettings",
    "SlackNotifier",
    "create_notifiers",
]
