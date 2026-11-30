"""Structured JSON logging with the investigation ID on every line.

Each log record becomes one JSON object per line on stderr. The investigation ID comes
from a context variable, so every line logged while an investigation runs carries it,
including the lines of libraries and of the threads that the agent starts for LLM calls.
Lines outside an investigation carry null. Messages are redacted before they are written.
"""

import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, TextIO

from kube_triage_agent.redact import DEFAULT_REDACTOR

investigation_id: ContextVar[str | None] = ContextVar("investigation_id", default=None)

# Attributes of every LogRecord. Any other attribute was passed through extra and is
# written as a field of its own.
_STANDARD_ATTRIBUTES = frozenset(logging.LogRecord("", 0, "", 0, "", None, None).__dict__) | {
    "message",
    "asctime",
    "taskName",
    "color_message",
}

# Libraries that log every HTTP request at INFO. Their lines are noise in the server log.
_QUIET_LOGGERS = ("httpx", "httpcore")


@contextmanager
def investigation_context(value: str) -> Iterator[None]:
    """Set the investigation ID for every log line inside the block."""
    token = investigation_id.set(value)
    try:
        yield
    finally:
        investigation_id.reset(token)


class JsonFormatter(logging.Formatter):
    """Formats a log record as a single line JSON object."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": DEFAULT_REDACTOR.redact(record.getMessage()),
            "investigation_id": getattr(record, "investigation_id", None) or investigation_id.get(),
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_ATTRIBUTES and key not in entry:
                entry[key] = DEFAULT_REDACTOR.redact_data(value)
        if record.exc_info:
            entry["exception"] = DEFAULT_REDACTOR.redact(self.formatException(record.exc_info))
        return json.dumps(entry, ensure_ascii=False, default=str)


def configure_json_logging(level: int = logging.INFO, stream: TextIO | None = None) -> None:
    """Send every log record to stderr, or to stream, as JSON lines."""
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(level)
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
