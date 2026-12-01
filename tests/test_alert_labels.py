"""Tests with the label sets of real alerts, as the kind cluster of the demo produced them.

The labels come from kube-prometheus-stack 94.2.1 with kube-state-metrics v2.20.0. A
kube-state-metrics series that is not about a pod carries the pod, container, and service
labels of the kube-state-metrics pod that exports it. Only its namespace label is the
namespace of the object. The standard alerts that do not aggregate those labels away keep
them, so the agent must investigate the object that the other labels name.
"""

import json
from typing import Any

import pytest
from kubernetes import client as k8s

from kube_triage_agent.agent import format_report_text, parse_alert
from kube_triage_agent.agent.context import ToolContext
from kube_triage_agent.agent.gather import gather_evidence
from kube_triage_agent.agent.subject import AlertSubject
from kube_triage_agent.k8s import K8sClients
from kube_triage_agent.notify.slack import build_message
from tests.builders import (
    autoscaler,
    configure_crashloop,
    crashloop_pod,
    deployment,
    endpoint,
    endpoint_slice,
    job,
    make_api,
    service,
    triage_report,
)

KSM_POD = "kube-prometheus-stack-kube-state-metrics-86bd9fff7b-fk6nf"
# The target labels that Prometheus adds to every series of kube-state-metrics.
KSM_TARGET = {
    "container": "kube-state-metrics",
    "endpoint": "http",
    "instance": "10.244.1.3:8080",
    "job": "kube-state-metrics",
    "pod": KSM_POD,
    "service": "kube-prometheus-stack-kube-state-metrics",
}
# The external label that Prometheus adds to every alert it sends to Alertmanager.
EXTERNAL = {"prometheus": "monitoring/kube-prometheus-stack-prometheus"}

KUBE_JOB_FAILED = {
    **KSM_TARGET,
    **EXTERNAL,
    "alertname": "KubeJobFailed",
    "condition": "true",
    "job_name": "invoice-export",
    "namespace": "demo",
    "severity": "warning",
}
KUBE_HPA_MAXED_OUT = {
    **KSM_TARGET,
    **EXTERNAL,
    "alertname": "KubeHpaMaxedOut",
    "horizontalpodautoscaler": "search-indexer",
    "namespace": "demo",
    "severity": "warning",
}
KUBE_DEPLOYMENT_REPLICAS_MISMATCH = {
    **KSM_TARGET,
    **EXTERNAL,
    "alertname": "KubeDeploymentReplicasMismatch",
    "deployment": "ledger-db",
    "namespace": "demo",
    "severity": "warning",
}
# KubeNodeNotReady keeps the labels of kube_node_status_condition, whose namespace label is
# the namespace of kube-state-metrics, because nodes are not namespaced.
KUBE_NODE_NOT_READY = {
    **KSM_TARGET,
    **EXTERNAL,
    "alertname": "KubeNodeNotReady",
    "condition": "Ready",
    "namespace": "monitoring",
    "node": "kube-triage-worker",
    "status": "true",
    "severity": "warning",
}
# The pod alerts of kube-state-metrics carry the pod of the series itself.
KUBE_POD_NOT_READY = {
    **EXTERNAL,
    "alertname": "KubePodNotReady",
    "job": "kube-state-metrics",
    "namespace": "demo",
    "pod": "payments-api-7fd767d755-fxhq5",
    "severity": "warning",
}
# CPUThrottlingHigh comes from the kubelet, whose service label names the kubelet Service.
CPU_THROTTLING_HIGH = {
    **EXTERNAL,
    "alertname": "CPUThrottlingHigh",
    "container": "payments-api",
    "instance": "172.18.0.3:10250",
    "namespace": "demo",
    "pod": "payments-api-7fd767d755-fxhq5",
    "service": "kube-prometheus-stack-kubelet",
    "severity": "info",
}
# The triage rules of this project aggregate the target labels away.
TRIAGE_ALERTS = {
    "JobFailed": {"job_name": "invoice-export", "namespace": "demo", "severity": "warning"},
    "HorizontalPodAutoscalerMaxedOut": {
        "horizontalpodautoscaler": "search-indexer",
        "namespace": "demo",
        "severity": "warning",
    },
    "PersistentVolumeClaimPending": {
        "namespace": "demo",
        "persistentvolumeclaim": "ledger-data",
        "severity": "warning",
    },
    "ServiceWithoutReadyEndpoints": {
        "namespace": "demo",
        "service": "pricing-api",
        "severity": "critical",
    },
}


def webhook_alert(labels: dict[str, str]) -> dict[str, Any]:
    return {
        "status": "firing",
        "labels": labels,
        "annotations": {},
        "startsAt": "2026-12-01T12:50:12.364Z",
        "fingerprint": "3c3adcb7be5227f4",
    }


def triage_alert(name: str) -> dict[str, Any]:
    return webhook_alert(
        {**TRIAGE_ALERTS[name], **EXTERNAL, "alertname": name, "triage": "enabled"}
    )


def gather(raw_alert: dict[str, Any], clients: K8sClients) -> list[str]:
    context = ToolContext(incident=parse_alert(raw_alert), clients=clients)
    return [record.source for record in gather_evidence(context)]


@pytest.mark.parametrize(
    ("labels", "subject", "target"),
    [
        (
            KUBE_JOB_FAILED,
            AlertSubject("Job", "invoice-export", "demo"),
            "Job demo/invoice-export",
        ),
        (
            KUBE_HPA_MAXED_OUT,
            AlertSubject("HorizontalPodAutoscaler", "search-indexer", "demo"),
            "HorizontalPodAutoscaler demo/search-indexer",
        ),
        (
            KUBE_DEPLOYMENT_REPLICAS_MISMATCH,
            AlertSubject("Deployment", "ledger-db", "demo"),
            "Deployment demo/ledger-db",
        ),
        (
            KUBE_NODE_NOT_READY,
            AlertSubject("Node", "kube-triage-worker"),
            "Node kube-triage-worker",
        ),
        (KUBE_POD_NOT_READY, None, "demo/payments-api-7fd767d755-fxhq5"),
        (CPU_THROTTLING_HIGH, None, "demo/payments-api-7fd767d755-fxhq5"),
    ],
)
def test_standard_alerts_name_their_object_and_not_the_exporter_pod(
    labels: dict[str, str], subject: AlertSubject | None, target: str
) -> None:
    incident = parse_alert(webhook_alert(labels))

    assert incident.subject == subject
    assert incident.target == target
    assert KSM_POD not in incident.target
    if subject is not None:
        assert incident.target_container is None


@pytest.mark.parametrize(
    ("name", "subject"),
    [
        ("JobFailed", AlertSubject("Job", "invoice-export", "demo")),
        (
            "HorizontalPodAutoscalerMaxedOut",
            AlertSubject("HorizontalPodAutoscaler", "search-indexer", "demo"),
        ),
        (
            "PersistentVolumeClaimPending",
            AlertSubject("PersistentVolumeClaim", "ledger-data", "demo"),
        ),
        ("ServiceWithoutReadyEndpoints", AlertSubject("Service", "pricing-api", "demo")),
    ],
)
def test_triage_alerts_name_their_object(name: str, subject: AlertSubject) -> None:
    assert parse_alert(triage_alert(name)).subject == subject


def test_kube_job_failed_investigates_the_job_and_never_reads_the_exporter_pod() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.return_value = job("invoice-export", cron_job=None)
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    sources = gather(webhook_alert(KUBE_JOB_FAILED), clients)

    assert sources == ["job_status", "namespace_events"]
    assert mocks.batch.read_namespaced_job.call_args.args == ("invoice-export", "demo")
    mocks.core.read_namespaced_pod.assert_not_called()
    mocks.core.read_namespaced_service.assert_not_called()


def test_kube_hpa_maxed_out_investigates_the_autoscaler() -> None:
    clients, mocks = make_api()
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.return_value = autoscaler(
        "search-indexer", target="search-indexer", current=2, desired=2, max_replicas=2
    )
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    sources = gather(webhook_alert(KUBE_HPA_MAXED_OUT), clients)

    assert sources == ["autoscaler_status", "namespace_events"]
    read = mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.call_args
    assert read.args == ("search-indexer", "demo")
    mocks.core.read_namespaced_pod.assert_not_called()


def test_kube_deployment_replicas_mismatch_investigates_the_deployment() -> None:
    clients, mocks = make_api()
    mocks.apps.read_namespaced_deployment.return_value = deployment("ledger-db")
    mocks.apps.list_namespaced_replica_set.return_value = k8s.V1ReplicaSetList(items=[])
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    sources = gather(webhook_alert(KUBE_DEPLOYMENT_REPLICAS_MISMATCH), clients)

    assert sources == ["rollout_history", "autoscalers", "namespace_events"]
    assert mocks.apps.read_namespaced_deployment.call_args.args == ("ledger-db", "demo")
    mocks.core.read_namespaced_pod.assert_not_called()


def test_kube_node_not_ready_investigates_the_node_and_not_the_monitoring_namespace() -> None:
    clients, mocks = make_api()
    mocks.core.read_node.return_value = k8s.V1Node(
        metadata=k8s.V1ObjectMeta(name="kube-triage-worker")
    )

    sources = gather(webhook_alert(KUBE_NODE_NOT_READY), clients)

    assert sources == ["node_conditions", "node_events"]
    assert mocks.core.read_node.call_args.args == ("kube-triage-worker",)
    mocks.core.read_namespaced_pod.assert_not_called()
    mocks.core.list_namespaced_event.assert_not_called()


def test_cpu_throttling_high_stays_a_pod_investigation_despite_its_service_label() -> None:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)

    sources = gather(webhook_alert(CPU_THROTTLING_HIGH), clients)

    assert sources[:3] == ["pod_status", "pod_events", "pod_logs"]
    assert mocks.core.read_namespaced_pod.call_args.args == (
        "payments-api-7fd767d755-fxhq5",
        "demo",
    )
    mocks.core.read_namespaced_service.assert_not_called()


def test_service_alert_adds_the_pod_that_is_not_ready() -> None:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    mocks.core.read_namespaced_service.return_value = service("pricing-api")
    mocks.discovery.list_namespaced_endpoint_slice.return_value = k8s.V1EndpointSliceList(
        items=[
            endpoint_slice("pricing-api", endpoint("payments-api-7fd767d755-fxhq5", ready=False))
        ]
    )
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[crashloop_pod()])

    sources = gather(triage_alert("ServiceWithoutReadyEndpoints"), clients)

    assert sources == ["service_endpoints", "pod_status", "pod_events", "namespace_events"]
    assert mocks.core.read_namespaced_pod.call_args.args == (
        "payments-api-7fd767d755-fxhq5",
        "demo",
    )


def test_reports_leave_out_the_container_of_the_exporter() -> None:
    report = triage_report(webhook_alert(KUBE_JOB_FAILED))

    text = format_report_text(report)
    message = json.dumps(build_message(report))

    assert text.startswith("Triage report: KubeJobFailed on Job demo/invoice-export\n")
    assert "kube-state-metrics" not in text.splitlines()[0]
    assert "*Container*" not in message
    assert KSM_POD not in message
