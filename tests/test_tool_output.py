"""Tests for truncation and rendering of tool output."""

import json

import pytest
from pydantic import BaseModel

from kube_triage_agent.k8s.models import PodLogs
from kube_triage_agent.redact import REDACTED
from kube_triage_agent.results import ErrorKind, ToolError
from kube_triage_agent.tool_output import render_tool_output, truncate_text


def test_short_text_is_unchanged() -> None:
    assert truncate_text("hello", 10) == "hello"
    assert truncate_text("hello", 5) == "hello"


@pytest.mark.parametrize("max_chars", [1, 10, 40, 41, 100, 999])
@pytest.mark.parametrize("keep", ["head", "tail"])
def test_truncated_text_never_exceeds_the_limit(max_chars: int, keep: str) -> None:
    text = "\n".join(f"line {i}" for i in range(500))

    result = truncate_text(text, max_chars, keep=keep)  # type: ignore[arg-type]

    assert len(result) <= max_chars


def test_head_truncation_keeps_the_beginning_and_reports_removed_characters() -> None:
    text = "a" * 1000

    result = truncate_text(text, 100)

    assert result.startswith("a" * 50)
    marker = result.splitlines()[-1]
    removed = int(marker.removeprefix("[truncated ").removesuffix(" characters]"))
    assert removed == 1000 - result.index("\n")


def test_tail_truncation_keeps_the_end_and_starts_at_a_line_boundary() -> None:
    text = "\n".join(f"line {i:04d}" for i in range(1000))

    result = truncate_text(text, 200, keep="tail")

    lines = result.splitlines()
    assert lines[0].startswith("[truncated ")
    assert lines[-1] == "line 0999"
    assert all(line.startswith("line ") and len(line) == 9 for line in lines[1:])


def test_zero_limit_returns_empty_text() -> None:
    assert truncate_text("anything", 0) == ""


class Nested(BaseModel):
    message: str
    labels: dict[str, str]
    note: str | None = None


def test_render_redacts_every_string_and_sensitive_key() -> None:
    result = Nested(
        message="connect postgres://app:s3cr3t@db/app failed",
        labels={"password": "hunter2", "app": "web"},
    )

    output = json.loads(render_tool_output(result, max_chars=10_000))

    assert output == {
        "message": f"connect postgres://app:{REDACTED}@db/app failed",
        "labels": {"password": REDACTED, "app": "web"},
    }


def test_render_omits_unset_fields_and_supports_indentation() -> None:
    error = ToolError(error=ErrorKind.NOT_FOUND, message="Pod demo/web was not found.")

    compact = render_tool_output(error, max_chars=10_000)
    indented = render_tool_output(error, max_chars=10_000, indent=2)

    assert compact == '{"error": "not_found", "message": "Pod demo/web was not found."}'
    assert json.loads(indented) == json.loads(compact)
    assert "\n  " in indented


def test_render_truncates_to_the_maximum_size() -> None:
    logs = PodLogs(
        namespace="demo",
        pod="web",
        previous=False,
        tail_lines=100,
        line_count=1000,
        truncated=False,
        text="x" * 50_000,
    )

    output = render_tool_output(logs, max_chars=1000)

    assert len(output) <= 1000
    assert "[truncated " in output
