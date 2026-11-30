"""Tests for the notifiers. The Slack tests use a mock transport and make no HTTP calls."""

import io
import json
from typing import Any

import httpx
import pytest

from kube_triage_agent.agent import SuggestedCommand
from kube_triage_agent.agent.models import KeyEvidence
from kube_triage_agent.notify import (
    ConsoleNotifier,
    NotificationError,
    NotifierConfigError,
    NotifierSettings,
    SlackNotifier,
    create_notifiers,
)
from kube_triage_agent.notify.slack import (
    DEFAULT_COLOR,
    MAX_HEADER_CHARS,
    MAX_SECTION_CHARS,
    build_message,
)
from tests.builders import alert, triage_report

WEBHOOK_URL = "https://hooks.slack.com/services/T0000/B0000/abcdefghijklmnop"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("NOTIFIERS", "SLACK_WEBHOOK_URL"):
        monkeypatch.delenv(name, raising=False)


def settings(**values: Any) -> NotifierSettings:
    return NotifierSettings(_env_file=None, **values)


# Selection


def test_console_is_the_default_notifier() -> None:
    notifiers = create_notifiers(settings())

    assert [type(notifier) for notifier in notifiers] == [ConsoleNotifier]


def test_notifiers_come_from_a_comma_separated_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFIERS", " Slack, console ,slack ")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", WEBHOOK_URL)

    notifiers = create_notifiers(NotifierSettings(_env_file=None))

    assert [notifier.name for notifier in notifiers] == ["slack", "console"]


def test_an_empty_notifiers_variable_selects_the_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOTIFIERS", "")

    assert NotifierSettings(_env_file=None).notifiers == ["console"]


def test_an_unknown_notifier_is_rejected() -> None:
    with pytest.raises(
        NotifierConfigError, match=r"pagerduty.*Available notifiers: console, slack"
    ):
        create_notifiers(settings(notifiers="console,pagerduty"))


@pytest.mark.parametrize(
    ("url", "message"),
    [(None, "SLACK_WEBHOOK_URL is required"), ("ftp://example", "must start with")],
)
def test_the_slack_notifier_needs_a_webhook_url(url: str | None, message: str) -> None:
    with pytest.raises(NotifierConfigError, match=message):
        create_notifiers(settings(notifiers="slack", slack_webhook_url=url))


# Console


def test_console_notifier_prints_the_text_report() -> None:
    stream = io.StringIO()

    ConsoleNotifier(stream).send(triage_report())

    output = stream.getvalue()
    assert "Triage report: ContainerCrashLooping on demo/payments-api-7fd767d755-fxhq5" in output
    assert "Category: missing_config   Confidence: high" in output


# Slack message formatting


def section_texts(message: dict[str, Any]) -> list[str]:
    blocks = message["attachments"][0]["blocks"]
    return [
        block["text"]["text"] for block in blocks if block["type"] == "section" and "text" in block
    ]


def test_slack_message_has_the_severity_color_and_every_section() -> None:
    message = build_message(triage_report(investigation_id="abc123"))

    attachment = message["attachments"][0]
    blocks = attachment["blocks"]
    assert attachment["color"] == "#E01E5A"
    assert blocks[0] == {
        "type": "header",
        "text": {
            "type": "plain_text",
            "text": "Triage: ContainerCrashLooping on demo/payments-api-7fd767d755-fxhq5",
        },
    }
    assert [field["text"] for field in blocks[1]["fields"]] == [
        "*Severity*\ncritical",
        "*Category*\nmissing_config",
        "*Confidence*\nhigh",
        "*Container*\npayments-api",
    ]
    assert section_texts(message) == [
        "*Summary*\npayments-api exits on start because DATABASE_URL is not set.",
        "*Probable root cause*\nThe payments-api Deployment does not define DATABASE_URL.",
        "*Key evidence*\n- `pod_logs` fatal: required environment variable DATABASE_URL is not set",
        "*Remediation steps*\n1. Add DATABASE_URL to the payments-api container environment.",
        "*Suggested commands* (not executed by the agent)\n"
        "```kubectl -n demo describe deployment payments-api```",
    ]
    context = blocks[-1]["elements"][0]["text"]
    assert "using fake/fake with prompt v1" in context
    assert "Investigation abc123." in context
    assert message["text"].startswith(
        "Triage report: ContainerCrashLooping on demo/payments-api-7fd767d755-fxhq5. "
    )


@pytest.mark.parametrize(
    ("severity", "color"),
    [
        ("critical", "#E01E5A"),
        ("Warning", "#ECB22E"),
        ("info", "#36C5F0"),
        ("none", DEFAULT_COLOR),
    ],
)
def test_slack_color_follows_the_severity(severity: str, color: str) -> None:
    message = build_message(triage_report(alert(severity=severity)))

    assert message["attachments"][0]["color"] == color


def test_slack_message_escapes_control_sequences() -> None:
    report = triage_report().model_copy(
        update={
            "summary": "Ping <!channel> & <@U123>",
            "suggested_commands": [SuggestedCommand(command="echo ```done``` > /tmp/out")],
        }
    )

    message = build_message(report)

    texts = section_texts(message)
    assert texts[0] == "*Summary*\nPing &lt;!channel&gt; &amp; &lt;@U123&gt;"
    assert texts[-1].endswith("```echo '''done''' &gt; /tmp/out```")
    assert "<!channel>" not in json.dumps(message)


def test_slack_message_stays_within_the_block_limits() -> None:
    long_text = "word & " * 1000
    report = triage_report(alert(alertname="A" * 300)).model_copy(
        update={
            "summary": long_text,
            "key_evidence": [KeyEvidence(source="pod_logs", detail=long_text)] * 5,
            "suggested_commands": [SuggestedCommand(command=long_text)] * 5,
        }
    )

    message = build_message(report)

    blocks = message["attachments"][0]["blocks"]
    assert len(blocks[0]["text"]["text"]) <= MAX_HEADER_CHARS
    for text in section_texts(message):
        assert len(text) <= MAX_SECTION_CHARS
        assert not text.endswith("&am...")
    assert section_texts(message)[-1].endswith("...```")
    assert len(message["text"]) <= MAX_SECTION_CHARS


# Slack delivery


def test_slack_notifier_posts_the_message_to_the_webhook() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text="ok")

    notifier = SlackNotifier(
        WEBHOOK_URL, client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    report = triage_report()

    notifier.send(report)

    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert str(requests[0].url) == WEBHOOK_URL
    assert json.loads(requests[0].content) == build_message(report)


def test_slack_rejection_raises_without_revealing_the_webhook_url() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(404, text="no_service"))
    notifier = SlackNotifier(WEBHOOK_URL, client=httpx.Client(transport=transport))

    with pytest.raises(NotificationError, match="status 404: no_service") as raised:
        notifier.send(triage_report())

    assert WEBHOOK_URL not in str(raised.value)


def test_slack_connection_error_raises_without_revealing_the_webhook_url() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot connect to {request.url}")

    notifier = SlackNotifier(
        WEBHOOK_URL, client=httpx.Client(transport=httpx.MockTransport(handler))
    )

    with pytest.raises(NotificationError, match="ConnectError") as raised:
        notifier.send(triage_report())

    assert WEBHOOK_URL not in str(raised.value)
    assert raised.value.__cause__ is None
