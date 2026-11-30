"""A notifier that prints the triage report as plain text."""

import sys
import threading
from typing import Self, TextIO

from kube_triage_agent.agent.models import TriageReport
from kube_triage_agent.agent.output import format_report_text
from kube_triage_agent.notify.base import Notifier, NotifierSettings


class ConsoleNotifier(Notifier):
    """Prints each report to stdout, or to the given stream, while logs go to stderr."""

    name = "console"

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream = stream
        # Concurrent investigations finish independently, so writes are serialized to
        # keep the lines of two reports from interleaving.
        self._lock = threading.Lock()

    @classmethod
    def from_settings(cls, settings: NotifierSettings) -> Self:
        return cls()

    def send(self, report: TriageReport) -> None:
        stream = self._stream or sys.stdout
        with self._lock:
            stream.write(format_report_text(report) + "\n\n")
            stream.flush()
