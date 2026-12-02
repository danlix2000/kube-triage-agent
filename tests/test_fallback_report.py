"""Tests for the evidence-based fallback report on the broader evidence types."""

from datetime import UTC, datetime, timedelta
from typing import Any

from kubernetes import client as k8s

from kube_triage_agent.agent import parse_alert
from kube_triage_agent.agent.context import ToolContext
from kube_triage_agent.agent.gather import gather_evidence
from kube_triage_agent.agent.models import ReportDraft
from kube_triage_agent.agent.report import fallback_report
from kube_triage_agent.k8s import K8sClients
from tests.builders import (
    alert,
    api_error,
    autoscaler,
    claim,
    configure_crashloop,
    cron_job,
    endpoint,
    endpoint_slice,
    event,
    job,
    job_pod,
    make_api,
    service,
)


def object_alert(alertname: str, **labels: str) -> dict[str, Any]:
    raw = alert(alertname, pod=None, **labels)
    del raw["labels"]["container"]
    return raw


def fallback(raw_alert: dict[str, Any], clients: K8sClients) -> ReportDraft:
    incident = parse_alert(raw_alert)
    evidence = gather_evidence(ToolContext(incident=incident, clients=clients))
    return fallback_report(incident, evidence, "the model call failed")


def details(report: ReportDraft) -> list[str]:
    return [item.detail for item in report.key_evidence]


def test_job_alert_fallback_states_the_failure_and_suggests_describing_the_job() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.return_value = job()
    mocks.batch.read_namespaced_cron_job.return_value = cron_job()
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[job_pod("backup-a")])
    mocks.core.read_namespaced_pod_log.return_value = "error: cannot reach s3 bucket\n"
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    report = fallback(object_alert("KubeJobFailed", job_name="backup-29000000"), clients)

    assert details(report)[:3] == [
        "Job backup-29000000 has 0 active, 0 succeeded, and 3 failed pods.",
        "Job condition Failed: BackoffLimitExceeded: Job has reached the specified backoff limit",
        "Failed pod backup-a: Last log line: error: cannot reach s3 bucket",
    ]
    assert any(d.startswith("CronJob backup with schedule */30 * * * *") for d in details(report))
    assert [c.command for c in report.suggested_commands] == [
        "kubectl describe job backup-29000000 -n demo"
    ]
    assert report.root_cause_category.value == "unknown"


def test_node_alert_fallback_reports_pressure_and_node_events() -> None:
    clients, mocks = make_api()
    mocks.core.read_node.return_value = k8s.V1Node(
        metadata=k8s.V1ObjectMeta(name="kube-triage-worker"),
        status=k8s.V1NodeStatus(
            conditions=[
                k8s.V1NodeCondition(type="Ready", status="True"),
                k8s.V1NodeCondition(type="MemoryPressure", status="True"),
            ]
        ),
    )
    mocks.core.list_event_for_all_namespaces.return_value = k8s.CoreV1EventList(
        items=[
            event(
                "EvictionThresholdMet",
                "Attempting to reclaim memory",
                last_seen=datetime.now(UTC) - timedelta(minutes=2),
                kind="Node",
                name="kube-triage-worker",
            )
        ]
    )

    raw = {"labels": {"alertname": "KubeNodePressure", "node": "kube-triage-worker"}}
    report = fallback(raw, clients)

    assert details(report) == [
        "Node kube-triage-worker: ready True, memory pressure.",
        "EvictionThresholdMet (x1): Attempting to reclaim memory",
    ]
    assert [c.command for c in report.suggested_commands] == [
        "kubectl describe node kube-triage-worker"
    ]


def test_volume_alert_fallback_names_a_missing_storage_class() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_persistent_volume_claim.return_value = claim()
    mocks.storage.read_storage_class.side_effect = api_error(
        404, 'storageclasses.storage.k8s.io "fast" not found', "Not Found"
    )
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    report = fallback(object_alert("ClaimPending", persistentvolumeclaim="data"), clients)

    assert details(report)[0] == "PersistentVolumeClaim data is Pending with StorageClass fast."
    assert details(report)[1].startswith("StorageClass fast was not found.")


def test_autoscaler_alert_fallback_reports_the_scaling_limit() -> None:
    clients, mocks = make_api()
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.return_value = autoscaler()
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    report = fallback(object_alert("KubeHpaMaxedOut", horizontalpodautoscaler="web"), clients)

    assert details(report)[0] == (
        "HorizontalPodAutoscaler web of Deployment/web has 10 current and 10 desired replicas, "
        "between 2 and 10. ScalingLimited: TooManyReplicas: the desired replica count is more "
        "than the maximum replica count"
    )


def test_pod_alert_fallback_reports_services_without_ready_endpoints() -> None:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    mocks.core.list_namespaced_service.return_value = k8s.V1ServiceList(
        items=[service("payments-api")]
    )
    mocks.discovery.list_namespaced_endpoint_slice.return_value = k8s.V1EndpointSliceList(
        items=[endpoint_slice("payments-api", endpoint("payments-api-0", ready=False))]
    )

    report = fallback(alert("PodNotReady"), clients)

    assert "Service payments-api has 0 ready and 1 not ready endpoints." in details(report)
    assert report.suggested_commands[0].command.startswith("kubectl describe pod ")


def test_service_alert_fallback_shows_a_selector_that_matches_no_pod() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_service.return_value = service("pricing-api")
    mocks.core.list_namespaced_pod.side_effect = [
        k8s.V1PodList(items=[]),
        k8s.V1PodList(
            items=[
                k8s.V1Pod(
                    metadata=k8s.V1ObjectMeta(
                        name="pricing-service-1",
                        labels={"app.kubernetes.io/name": "pricing-service"},
                    )
                )
            ]
        ),
    ]
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    report = fallback(object_alert("ServiceWithoutReadyEndpoints", service="pricing-api"), clients)

    assert details(report)[0] == (
        "Service pricing-api has 0 ready and 0 not ready endpoints, and its selector "
        "app.kubernetes.io/name=pricing-api matches 0 pods. On the pods of the namespace, "
        "app.kubernetes.io/name is pricing-service."
    )
    assert [c.command for c in report.suggested_commands] == [
        "kubectl describe service pricing-api -n demo"
    ]


def test_service_alert_fallback_describes_each_selector_key_in_its_own_sentence() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_service.return_value = service(
        "pricing-api", selector={"app": "pricing-api", "tier": "backend"}
    )
    mocks.core.list_namespaced_pod.side_effect = [
        k8s.V1PodList(items=[]),
        k8s.V1PodList(
            items=[
                k8s.V1Pod(
                    metadata=k8s.V1ObjectMeta(
                        name="pricing-service-1",
                        labels={"app": "pricing-service", "tier": "backend"},
                    )
                )
            ]
        ),
    ]
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    report = fallback(object_alert("ServiceWithoutReadyEndpoints", service="pricing-api"), clients)

    assert details(report)[0] == (
        "Service pricing-api has 0 ready and 0 not ready endpoints, and its selector "
        "app=pricing-api,tier=backend matches 0 pods. On the pods of the namespace, app is "
        "pricing-service. On the pods of the namespace, tier is backend."
    )
