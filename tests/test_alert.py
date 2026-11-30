"""Tests for normalizing Alertmanager alerts into incidents."""

from datetime import UTC, datetime

import pytest

from kube_triage_agent.agent import AlertParseError, manual_alert, parse_alert
from kube_triage_agent.agent.alert import label_fingerprint
from tests.builders import alert


def test_parse_alert_normalizes_an_alertmanager_alert() -> None:
    incident = parse_alert(alert())

    assert incident.alert_name == "ContainerCrashLooping"
    assert incident.status == "firing"
    assert incident.severity == "critical"
    assert incident.namespace == "demo"
    assert incident.pod == "payments-api-7fd767d755-fxhq5"
    assert incident.container == "payments-api"
    assert incident.labels["triage"] == "enabled"
    assert incident.annotations == {"summary": "Container payments-api is crash looping."}
    assert incident.starts_at == datetime(2026, 11, 30, 11, 58, 0, 123456, tzinfo=UTC)
    assert incident.fingerprint == "3c4c7a5b6f2f1e0d"
    assert incident.target == "demo/payments-api-7fd767d755-fxhq5"


def test_parse_alert_takes_the_first_firing_alert_of_a_webhook_payload() -> None:
    resolved = {**alert("PodNotReady"), "status": "resolved"}
    payload = {
        "version": "4",
        "status": "firing",
        "alerts": [resolved, alert("ContainerOOMKilled")],
    }

    incident = parse_alert(payload)

    assert incident.alert_name == "ContainerOOMKilled"


def test_parse_alert_computes_the_alertmanager_fingerprint_when_missing() -> None:
    raw = alert()
    del raw["fingerprint"]

    incident = parse_alert(raw)

    assert incident.fingerprint == label_fingerprint(raw["labels"])
    assert len(incident.fingerprint) == 16


def test_label_fingerprint_matches_alertmanager() -> None:
    # The Watchdog alert and fingerprint as reported by the Alertmanager of the kind cluster.
    watchdog = {
        "alertname": "Watchdog",
        "prometheus": "monitoring/kube-prometheus-stack-prometheus",
        "severity": "none",
    }

    assert label_fingerprint(watchdog) == "7da76e02b5888fb5"
    assert label_fingerprint({}) == "cbf29ce484222325"
    assert label_fingerprint({"a": "b"}) != label_fingerprint({"a": "c"})


def test_parse_alert_handles_missing_optional_fields() -> None:
    incident = parse_alert({"labels": {"alertname": "KubeNodeNotReady"}})

    assert incident.severity == "unknown"
    assert incident.namespace is None
    assert incident.pod is None
    assert incident.starts_at is None
    assert incident.target == "cluster"


@pytest.mark.parametrize(
    "payload",
    [
        {"labels": {}},
        {"labels": {"alertname": "  "}},
        {"labels": "not-an-object"},
        {"alerts": []},
        {"labels": {"alertname": "X"}, "startsAt": "yesterday"},
    ],
)
def test_parse_alert_rejects_unusable_input(payload: dict[str, object]) -> None:
    with pytest.raises(AlertParseError):
        parse_alert(payload)


def test_manual_alert_parses_into_an_incident() -> None:
    now = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)

    incident = parse_alert(manual_alert("demo", "web-1", container="app", now=now))

    assert incident.alert_name == "ManualInvestigation"
    assert incident.severity == "not provided"
    assert (incident.namespace, incident.pod, incident.container) == ("demo", "web-1", "app")
    assert incident.starts_at == now
