"""Tests for the Alertmanager webhook server.

The investigation is a fake function and the server runs in process through the FastAPI
test client, so no test calls a model, a cluster, or a network endpoint.
"""

import copy
import io
import json
import logging
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient

from kube_triage_agent.agent import TriageReport, parse_alert
from kube_triage_agent.agent.alert import label_fingerprint
from kube_triage_agent.agent.deadline import call_with_deadline
from kube_triage_agent.logs import JsonFormatter
from kube_triage_agent.notify import NotificationError, Notifier, NotifierSettings
from kube_triage_agent.server import (
    AlertmanagerWebhook,
    Deduplicator,
    InvestigationService,
    create_app,
)
from tests.builders import triage_report

FIXTURE = Path(__file__).parent / "fixtures" / "alertmanager-firing.json"
URL = "/webhook/alertmanager"
WAIT_SECONDS = 5.0


def load_payload() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return payload


def payload_for(*pods: str, status: str = "firing") -> dict[str, Any]:
    """The sample payload with one alert for each pod."""
    payload = load_payload()
    template = payload["alerts"][0]
    payload["alerts"] = []
    for pod in pods:
        alert = copy.deepcopy(template)
        alert["status"] = status
        alert["labels"]["pod"] = pod
        alert["fingerprint"] = label_fingerprint(alert["labels"])
        payload["alerts"].append(alert)
    payload["status"] = status
    return payload


class RecordingNotifier(Notifier):
    """Records reports and lets a test wait for them."""

    name = "recording"

    def __init__(self, *, fail: bool = False) -> None:
        self.reports: list[TriageReport] = []
        self.fail = fail
        self.closed = False
        self._condition = threading.Condition()

    @classmethod
    def from_settings(cls, settings: NotifierSettings) -> Self:
        return cls()

    def send(self, report: TriageReport) -> None:
        with self._condition:
            self.reports.append(report)
            self._condition.notify_all()
        if self.fail:
            raise NotificationError("delivery failed")

    def wait_for(self, count: int) -> list[TriageReport]:
        with self._condition:
            arrived = self._condition.wait_for(
                lambda: len(self.reports) >= count, timeout=WAIT_SECONDS
            )
            assert arrived, f"{len(self.reports)} of {count} reports arrived"
            return list(self.reports)

    def close(self) -> None:
        self.closed = True


def investigate_ok(alert: Mapping[str, Any]) -> TriageReport:
    return triage_report(dict(alert), input_tokens=100, output_tokens=20)


def never_called(alert: Mapping[str, Any]) -> TriageReport:
    raise AssertionError("no investigation was expected")


@contextmanager
def running(service: InvestigationService, token: str | None = None) -> Iterator[TestClient]:
    with TestClient(create_app(service, webhook_token=token)) as client:
        yield client


def drain(client: TestClient, service: InvestigationService) -> None:
    """Wait until every queued alert is investigated and notified."""
    client.portal.call(service.drain)  # type: ignore[union-attr]


def outcomes(response: Any) -> list[str]:
    return [alert["outcome"] for alert in response.json()["alerts"]]


# Payload parsing


def test_sample_payload_is_a_valid_alertmanager_webhook() -> None:
    payload = AlertmanagerWebhook.model_validate(load_payload())

    alert = payload.alerts[0]
    assert payload.status == "firing"
    assert payload.receiver == "triage-agent"
    assert alert.fingerprint == label_fingerprint(alert.labels)
    incident = parse_alert(alert.model_dump(by_alias=True))
    assert incident.alert_name == "ContainerCrashLooping"
    assert incident.pod == "payments-api-7fd767d755-fxhq5"
    assert incident.fingerprint == alert.fingerprint


def test_firing_alert_is_accepted_at_once_and_investigated_in_the_background() -> None:
    release = threading.Event()
    seen: list[Mapping[str, Any]] = []

    def investigate(alert: Mapping[str, Any]) -> TriageReport:
        seen.append(alert)
        assert release.wait(WAIT_SECONDS)
        return investigate_ok(alert)

    notifier = RecordingNotifier()
    service = InvestigationService(investigate, [notifier])
    with running(service) as client:
        response = client.post(URL, json=load_payload())

        # The response arrives while the investigation is still blocked.
        assert response.status_code == 202
        result = response.json()["alerts"][0]
        assert result["outcome"] == "queued"
        assert result["alert_name"] == "ContainerCrashLooping"
        assert result["fingerprint"] == "d0f1f352d918a6d4"
        assert notifier.reports == []
        release.set()
        report = notifier.wait_for(1)[0]

    assert report.metadata.investigation_id == result["investigation_id"]
    assert seen[0]["labels"]["pod"] == "payments-api-7fd767d755-fxhq5"
    assert seen[0]["startsAt"] == "2026-11-30T11:58:00.123456789Z"
    assert notifier.closed


def test_resolved_alerts_are_logged_and_skipped(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    service = InvestigationService(never_called, [])
    with running(service) as client:
        response = client.post(URL, json=payload_for("payments-api-1", status="resolved"))
        drain(client, service)

    assert response.status_code == 202
    assert response.json()["alerts"][0]["investigation_id"] is None
    assert outcomes(response) == ["resolved"]
    assert "Resolved alert skipped" in caplog.messages


def test_only_the_firing_alerts_of_a_mixed_payload_are_investigated() -> None:
    payload = payload_for("payments-api-1", "payments-api-2")
    payload["alerts"][1]["status"] = "resolved"
    notifier = RecordingNotifier()
    service = InvestigationService(investigate_ok, [notifier])
    with running(service) as client:
        response = client.post(URL, json=payload)
        drain(client, service)

    assert outcomes(response) == ["queued", "resolved"]
    assert [report.incident.pod for report in notifier.reports] == ["payments-api-1"]


def _without_alerts(payload: dict[str, Any]) -> None:
    del payload["alerts"]


def _empty_alerts(payload: dict[str, Any]) -> None:
    payload["alerts"] = []


def _without_alertname(payload: dict[str, Any]) -> None:
    del payload["alerts"][0]["labels"]["alertname"]


def _unknown_status(payload: dict[str, Any]) -> None:
    payload["alerts"][0]["status"] = "pending"


def _invalid_timestamp(payload: dict[str, Any]) -> None:
    payload["alerts"][0]["startsAt"] = "yesterday"


def _labels_not_an_object(payload: dict[str, Any]) -> None:
    payload["alerts"][0]["labels"] = ["alertname"]


@pytest.mark.parametrize(
    "corrupt",
    [
        _without_alerts,
        _empty_alerts,
        _without_alertname,
        _unknown_status,
        _invalid_timestamp,
        _labels_not_an_object,
    ],
)
def test_invalid_payloads_are_rejected(corrupt: Callable[[dict[str, Any]], None]) -> None:
    payload = load_payload()
    corrupt(payload)
    service = InvestigationService(never_called, [])
    with running(service) as client:
        response = client.post(URL, json=payload)
        drain(client, service)

    assert response.status_code == 422


def test_a_body_that_is_not_json_is_rejected() -> None:
    service = InvestigationService(never_called, [])
    with running(service) as client:
        response = client.post(
            URL, content=b"not json", headers={"Content-Type": "application/json"}
        )

    assert response.status_code == 422


# Deduplication


def test_deduplicator_honors_the_cooldown() -> None:
    now = [0.0]
    deduplicator = Deduplicator(1800, clock=lambda: now[0])

    assert not deduplicator.is_duplicate("a")
    deduplicator.record("a")
    now[0] = 1799.0
    assert deduplicator.is_duplicate("a")
    assert not deduplicator.is_duplicate("b")
    now[0] = 1800.0
    assert not deduplicator.is_duplicate("a")


def test_deduplicator_with_a_zero_cooldown_never_skips() -> None:
    deduplicator = Deduplicator(0)

    deduplicator.record("a")

    assert not deduplicator.is_duplicate("a")


def test_deduplicator_forgets_expired_fingerprints() -> None:
    now = [0.0]
    deduplicator = Deduplicator(60, clock=lambda: now[0])
    deduplicator.record("a")
    now[0] = 61.0

    deduplicator.record("b")

    assert set(deduplicator._queued_at) == {"b"}


def test_a_repeated_alert_is_investigated_once_within_the_cooldown() -> None:
    now = [0.0]
    notifier = RecordingNotifier()
    service = InvestigationService(
        investigate_ok, [notifier], cooldown_seconds=1800, clock=lambda: now[0]
    )
    with running(service) as client:
        first = client.post(URL, json=load_payload())
        repeated = client.post(URL, json=load_payload())
        now[0] = 1800.0
        after_cooldown = client.post(URL, json=load_payload())
        drain(client, service)

    assert outcomes(first) == ["queued"]
    assert outcomes(repeated) == ["duplicate"]
    assert repeated.json()["alerts"][0]["investigation_id"] is None
    assert outcomes(after_cooldown) == ["queued"]
    assert len(notifier.reports) == 2


# Concurrency


def test_concurrent_investigations_are_limited() -> None:
    release = threading.Event()
    started = threading.Semaphore(0)
    lock = threading.Lock()
    active = 0
    peak = 0

    def investigate(alert: Mapping[str, Any]) -> TriageReport:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        started.release()
        assert release.wait(WAIT_SECONDS)
        with lock:
            active -= 1
        return investigate_ok(alert)

    notifier = RecordingNotifier()
    service = InvestigationService(investigate, [notifier], concurrency=2)
    with running(service) as client:
        response = client.post(URL, json=payload_for("pod-1", "pod-2", "pod-3", "pod-4"))
        assert outcomes(response) == ["queued"] * 4

        assert started.acquire(timeout=WAIT_SECONDS)
        assert started.acquire(timeout=WAIT_SECONDS)
        # The third investigation waits for a free worker.
        assert not started.acquire(timeout=0.3)
        assert peak == 2
        release.set()
        notifier.wait_for(4)

    assert peak == 2


def test_alerts_beyond_the_queue_limit_are_dropped_and_not_remembered() -> None:
    release = threading.Event()

    def investigate(alert: Mapping[str, Any]) -> TriageReport:
        assert release.wait(WAIT_SECONDS)
        return investigate_ok(alert)

    notifier = RecordingNotifier()
    service = InvestigationService(investigate, [notifier], concurrency=1, max_queued=1)
    with running(service) as client:
        response = client.post(URL, json=payload_for("pod-1", "pod-2", "pod-3"))
        release.set()
        drain(client, service)
        retried = client.post(URL, json=payload_for("pod-3"))
        drain(client, service)

    assert outcomes(response) == ["queued", "queue_full", "queue_full"]
    assert outcomes(retried) == ["queued"]
    assert [report.incident.pod for report in notifier.reports] == ["pod-1", "pod-3"]


# Authentication


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Basic czNjcjN0"},
        {"Authorization": "s3cr3t"},
    ],
)
def test_webhook_rejects_requests_without_the_bearer_token(headers: dict[str, str]) -> None:
    service = InvestigationService(never_called, [])
    with running(service, token="s3cr3t") as client:
        response = client.post(URL, json=load_payload(), headers=headers)

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_webhook_accepts_the_bearer_token() -> None:
    notifier = RecordingNotifier()
    service = InvestigationService(investigate_ok, [notifier])
    with running(service, token="s3cr3t") as client:
        response = client.post(URL, json=load_payload(), headers={"Authorization": "Bearer s3cr3t"})
        drain(client, service)

    assert response.status_code == 202
    assert len(notifier.reports) == 1


def test_the_token_is_checked_before_the_payload() -> None:
    service = InvestigationService(never_called, [])
    with running(service, token="s3cr3t") as client:
        response = client.post(URL, json={"not": "a webhook"})

    assert response.status_code == 401


def test_probes_and_metrics_need_no_token() -> None:
    service = InvestigationService(never_called, [])
    with running(service, token="s3cr3t") as client:
        statuses = [client.get(path).status_code for path in ("/healthz", "/readyz", "/metrics")]

    assert statuses == [200, 200, 200]


# Probes and metrics


def test_readyz_reports_ready_only_while_the_workers_run() -> None:
    app = create_app(InvestigationService(never_called, []))
    stopped = TestClient(app)

    assert stopped.get("/healthz").json() == {"status": "ok"}
    assert stopped.get("/readyz").status_code == 503
    with TestClient(app) as client:
        assert client.get("/readyz").json() == {"status": "ready"}


def test_metrics_count_alerts_investigations_duration_and_tokens() -> None:
    def investigate(alert: Mapping[str, Any]) -> TriageReport:
        if alert["labels"]["pod"] == "broken":
            raise RuntimeError("the cluster is unreachable")
        return investigate_ok(alert)

    service = InvestigationService(investigate, [RecordingNotifier()])
    with running(service) as client:
        client.post(URL, json=payload_for("payments-api-1", "broken"))
        client.post(URL, json=payload_for("payments-api-1"))
        client.post(URL, json=payload_for("payments-api-1", status="resolved"))
        drain(client, service)
        response = client.get("/metrics")

    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    for line in (
        'kube_triage_alerts_received_total{outcome="queued"} 2.0',
        'kube_triage_alerts_received_total{outcome="duplicate"} 1.0',
        'kube_triage_alerts_received_total{outcome="resolved"} 1.0',
        'kube_triage_alerts_received_total{outcome="queue_full"} 0.0',
        'kube_triage_investigations_total{result="completed"} 1.0',
        'kube_triage_investigations_total{result="failed"} 1.0',
        "kube_triage_investigation_duration_seconds_count 2.0",
        'kube_triage_llm_tokens_total{type="input"} 100.0',
        'kube_triage_llm_tokens_total{type="output"} 20.0',
    ):
        assert line in text


def test_tokens_are_not_counted_when_the_provider_does_not_report_them() -> None:
    service = InvestigationService(lambda alert: triage_report(dict(alert)), [])
    with running(service) as client:
        client.post(URL, json=load_payload())
        drain(client, service)
        text = client.get("/metrics").text

    assert 'kube_triage_investigations_total{result="completed"} 1.0' in text
    assert 'kube_triage_llm_tokens_total{type="input"} 0.0' in text


# Notification and logging


def test_a_failing_notifier_does_not_stop_the_others(caplog: pytest.LogCaptureFixture) -> None:
    failing, working = RecordingNotifier(fail=True), RecordingNotifier()
    service = InvestigationService(investigate_ok, [failing, working])
    with running(service) as client:
        client.post(URL, json=load_payload())
        drain(client, service)

    assert len(failing.reports) == 1
    assert len(working.reports) == 1
    assert "Notification failed" in caplog.messages


def test_every_log_line_of_an_investigation_carries_its_id() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    previous_level = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)

    async def model_call() -> None:
        logging.getLogger("tests.llm").info("Model called")

    def investigate(alert: Mapping[str, Any]) -> TriageReport:
        logging.getLogger("tests.agent").info("Evidence gathered")
        # LLM calls run on an event loop in a thread of its own, which must keep the ID.
        call_with_deadline(model_call, 5)
        return investigate_ok(alert)

    service = InvestigationService(investigate, [RecordingNotifier()])
    try:
        with running(service) as client:
            result = client.post(URL, json=load_payload()).json()["alerts"][0]
            drain(client, service)
    finally:
        root.removeHandler(handler)
        root.setLevel(previous_level)

    lines = {line["message"]: line for line in map(json.loads, stream.getvalue().splitlines())}
    for message in (
        "Alert queued for investigation",
        "Investigation started",
        "Evidence gathered",
        "Model called",
        "Investigation completed",
        "Notification sent",
    ):
        assert lines[message]["investigation_id"] == result["investigation_id"], message
    assert lines["Investigation completed"]["root_cause_category"] == "missing_config"
    assert lines["Investigation workers started"]["investigation_id"] is None
