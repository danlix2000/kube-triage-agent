"""Tests for the structured JSON logging."""

import io
import json
import logging
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from kube_triage_agent.agent.deadline import call_with_deadline
from kube_triage_agent.logs import (
    JsonFormatter,
    ProbeAccessFilter,
    configure_json_logging,
    investigation_context,
    investigation_id,
)


def json_lines(emit: Callable[[logging.Logger], None]) -> list[dict[str, Any]]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("tests.logs")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        emit(logger)
    finally:
        logger.removeHandler(handler)
        logger.propagate = True
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_lines_carry_the_investigation_id_of_their_context() -> None:
    def emit(logger: logging.Logger) -> None:
        logger.info("before")
        with investigation_context("inv-1"):
            logger.info("inside %s", "value", extra={"alert_name": "ContainerOOMKilled"})
        logger.info("after")

    lines = json_lines(emit)

    assert [line["investigation_id"] for line in lines] == [None, "inv-1", None]
    inside = lines[1]
    assert inside["message"] == "inside value"
    assert inside["level"] == "info"
    assert inside["logger"] == "tests.logs"
    assert inside["alert_name"] == "ContainerOOMKilled"
    assert inside["time"].endswith("+00:00")


def test_an_explicit_investigation_id_takes_precedence() -> None:
    lines = json_lines(lambda logger: logger.info("queued", extra={"investigation_id": "inv-2"}))

    assert lines[0]["investigation_id"] == "inv-2"


def test_lines_are_redacted_and_include_exceptions() -> None:
    def emit(logger: logging.Logger) -> None:
        logger.info(
            "connecting with DB_PASSWORD=hunter2", extra={"dsn": "postgres://a:s3cr3t@db/a"}
        )
        try:
            raise RuntimeError("token=abc123")
        except RuntimeError:
            logger.exception("failed")

    lines = json_lines(emit)

    output = json.dumps(lines)
    assert "hunter2" not in output
    assert "s3cr3t" not in output
    assert "abc123" not in output
    assert "RuntimeError" in lines[1]["exception"]


def test_model_calls_keep_the_investigation_id() -> None:
    async def current() -> str | None:
        return investigation_id.get()

    with investigation_context("inv-3"):
        assert call_with_deadline(current, 5) == "inv-3"


@pytest.fixture
def restore_root_logger() -> Iterator[None]:
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    quiet = {name: logging.getLogger(name).level for name in ("httpx", "httpcore")}
    access = logging.getLogger("uvicorn.access")
    access_filters = list(access.filters)
    yield
    access.filters = access_filters
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)
    for name, previous in quiet.items():
        logging.getLogger(name).setLevel(previous)


@pytest.mark.usefixtures("restore_root_logger")
def test_configure_json_logging_writes_json_and_quiets_http_request_logs() -> None:
    stream = io.StringIO()

    configure_json_logging(stream=stream)
    logging.getLogger("tests.configure").info("hello")
    logging.getLogger("httpx").info("HTTP Request: GET http://prometheus")

    lines = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert [line["message"] for line in lines] == ["hello"]


@pytest.mark.usefixtures("restore_root_logger")
def test_access_lines_of_probes_and_metrics_are_not_logged() -> None:
    stream = io.StringIO()
    configure_json_logging(stream=stream)
    configure_json_logging(stream=stream)
    access = logging.getLogger("uvicorn.access")
    line = '%s - "%s %s HTTP/%s" %d'

    for path in ("/healthz", "/readyz", "/metrics", "/metrics?name=kube_triage"):
        access.info(line, "10.244.1.1:40100", "GET", path, "1.1", 200)
    access.info(line, "10.244.1.7:52498", "POST", "/webhook/alertmanager", "1.1", 202)

    messages = [json.loads(entry)["message"] for entry in stream.getvalue().splitlines()]
    assert messages == ['10.244.1.7:52498 - "POST /webhook/alertmanager HTTP/1.1" 202']
    assert sum(isinstance(item, ProbeAccessFilter) for item in access.filters) == 1
