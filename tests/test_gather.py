"""Tests for the evidence plan of each alert type, with mocked Kubernetes API responses."""

from typing import Any

import pytest
from kubernetes import client as k8s

from kube_triage_agent.agent import parse_alert
from kube_triage_agent.agent.context import ToolContext
from kube_triage_agent.agent.gather import gather_evidence
from kube_triage_agent.agent.models import EvidenceRecord
from kube_triage_agent.agent.subject import AlertSubject
from kube_triage_agent.k8s.models import AutoscalerList, JobStatus, ServiceEndpointsList
from tests.builders import (
    ApiMocks,
    alert,
    autoscaler,
    claim,
    configure_crashloop,
    crashloop_pod,
    cron_job,
    endpoint,
    endpoint_slice,
    job,
    job_pod,
    make_api,
    minutes_ago,
    service,
)

KSM_POD = "kube-prometheus-stack-kube-state-metrics-6d8f9c7b5-q2x4z"


def object_alert(alertname: str, pod: str | None = None, **labels: str) -> dict[str, Any]:
    """An alert about an object other than a pod, as kube-state-metrics series produce it."""
    raw = alert(alertname, pod=pod, **labels)
    del raw["labels"]["container"]
    return raw


def gather(raw_alert: dict[str, Any]) -> tuple[list[EvidenceRecord], ApiMocks]:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    context = ToolContext(incident=parse_alert(raw_alert), clients=clients)
    return gather_evidence(context), mocks


def gather_with(raw_alert: dict[str, Any], clients: Any) -> list[EvidenceRecord]:
    return gather_evidence(ToolContext(incident=parse_alert(raw_alert), clients=clients))


def sources(records: list[EvidenceRecord]) -> list[str]:
    return [record.source for record in records]


def record(records: list[EvidenceRecord], source: str) -> EvidenceRecord:
    return next(r for r in records if r.source == source)


# The object of an alert


@pytest.mark.parametrize(
    ("raw_alert", "expected"),
    [
        (
            object_alert("KubeJobFailed", pod=KSM_POD, job_name="backup-29000000"),
            AlertSubject("Job", "backup-29000000", "demo"),
        ),
        (
            object_alert("KubeJobNotCompleted", job_name="backup-29000000"),
            AlertSubject("Job", "backup-29000000", "demo"),
        ),
        (
            object_alert("BackupNotScheduled", cronjob="backup"),
            AlertSubject("CronJob", "backup", "demo"),
        ),
        (
            object_alert("KubeHpaMaxedOut", pod=KSM_POD, horizontalpodautoscaler="web"),
            AlertSubject("HorizontalPodAutoscaler", "web", "demo"),
        ),
        (
            object_alert("KubePersistentVolumeFillingUp", persistentvolumeclaim="data", node="w1"),
            AlertSubject("PersistentVolumeClaim", "data", "demo"),
        ),
        (
            object_alert("KubeDeploymentReplicasMismatch", pod=KSM_POD, deployment="web"),
            AlertSubject("Deployment", "web", "demo"),
        ),
        (
            object_alert("KubeStatefulSetReplicasMismatch", pod=KSM_POD, statefulset="db"),
            AlertSubject("StatefulSet", "db", "demo"),
        ),
        (
            object_alert("KubeNodeNotReady", pod=KSM_POD, node="kube-triage-worker"),
            AlertSubject("Node", "kube-triage-worker"),
        ),
        (
            {"labels": {"alertname": "NodeDiskFull", "node": "kube-triage-worker"}},
            AlertSubject("Node", "kube-triage-worker"),
        ),
        (
            {"labels": {"alertname": "NodeNotReady", "node": "kube-triage-worker"}},
            AlertSubject("Node", "kube-triage-worker"),
        ),
        (
            {
                "labels": {
                    "alertname": "NodeUnderPressure",
                    "node": "kube-triage-worker",
                    "condition": "MemoryPressure",
                }
            },
            AlertSubject("Node", "kube-triage-worker"),
        ),
        (
            object_alert("CheckoutErrorRateHigh", service="checkout-web"),
            AlertSubject("Service", "checkout-web", "demo"),
        ),
        (
            object_alert("ServiceWithoutReadyEndpoints", pod=KSM_POD, service="pricing-api"),
            AlertSubject("Service", "pricing-api", "demo"),
        ),
    ],
)
def test_alert_subject_names_the_object_of_the_alert(
    raw_alert: dict[str, Any], expected: AlertSubject
) -> None:
    assert parse_alert(raw_alert).subject == expected


@pytest.mark.parametrize(
    "raw_alert",
    [
        alert("ContainerCrashLooping"),
        alert("KubePodCrashLooping", job_name="backup-29000000"),
        alert("CPUThrottlingHigh"),
        # A pod alert of another rule that also names the Deployment stays a pod alert.
        alert("HighErrorRate", deployment="payments-api"),
        alert("PodOnBadNode", node="kube-triage-worker"),
        object_alert("KubeQuotaAlmostFull"),
    ],
)
def test_alert_subject_is_none_for_pod_and_namespace_alerts(raw_alert: dict[str, Any]) -> None:
    assert parse_alert(raw_alert).subject is None


# Alerts about objects other than pods


def test_job_alert_gathers_the_job_its_cronjob_and_namespace_warnings() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.return_value = job()
    mocks.batch.read_namespaced_cron_job.return_value = cron_job()
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[job_pod("backup-a")])
    mocks.core.read_namespaced_pod_log.return_value = "error: disk quota exceeded\n"
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    records = gather_with(
        object_alert("KubeJobFailed", pod=KSM_POD, job_name="backup-29000000"), clients
    )

    assert sources(records) == ["job_status", "cronjob_status", "namespace_events"]
    assert all(r.ok for r in records)
    assert "disk quota exceeded" in records[0].content
    mocks.core.read_namespaced_pod.assert_not_called()
    mocks.batch.read_namespaced_cron_job.assert_called_once()
    assert mocks.batch.read_namespaced_cron_job.call_args.args == ("backup", "demo")


def test_job_alert_for_a_job_without_a_cronjob_skips_the_cronjob() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.return_value = job(cron_job=None)
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    records = gather_with(object_alert("KubeJobNotCompleted", job_name="migrate"), clients)

    assert sources(records) == ["job_status", "namespace_events"]
    mocks.batch.read_namespaced_cron_job.assert_not_called()


def test_cronjob_alert_adds_the_most_recent_failed_job() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_cron_job.return_value = cron_job()
    mocks.batch.list_namespaced_job.return_value = k8s.V1JobList(
        items=[
            job("backup-2", uid="u2", created=minutes_ago(5), condition=None, active=1),
            job("backup-1", uid="u1", created=minutes_ago(35)),
        ]
    )
    mocks.batch.read_namespaced_job.return_value = job("backup-1", uid="u1")
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    records = gather_with(object_alert("BackupNotScheduled", cronjob="backup"), clients)

    assert sources(records) == ["cronjob_status", "job_status", "namespace_events"]
    assert mocks.batch.read_namespaced_job.call_args.args == ("backup-1", "demo")
    assert isinstance(records[1].result, JobStatus)


def test_autoscaler_alert_gathers_the_autoscaler_and_namespace_warnings() -> None:
    clients, mocks = make_api()
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.return_value = autoscaler()
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    records = gather_with(
        object_alert("KubeHpaMaxedOut", pod=KSM_POD, horizontalpodautoscaler="web"),
        clients,
    )

    assert sources(records) == ["autoscaler_status", "namespace_events"]
    assert '"at_max_replicas": true' in records[0].content
    mocks.core.read_namespaced_pod.assert_not_called()


def test_volume_alert_gathers_the_claim_and_namespace_warnings() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_persistent_volume_claim.return_value = claim(phase="Bound")
    mocks.storage.read_storage_class.return_value = k8s.V1StorageClass(
        metadata=k8s.V1ObjectMeta(name="fast"), provisioner="ebs.csi.aws.com"
    )
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    records = gather_with(
        object_alert("KubePersistentVolumeFillingUp", persistentvolumeclaim="data", node="w1"),
        clients,
    )

    assert sources(records) == ["pvc_status", "namespace_events"]
    mocks.core.read_node.assert_not_called()


def test_deployment_alert_gathers_rollout_autoscalers_and_namespace_warnings() -> None:
    records, mocks = gather(
        object_alert("KubeDeploymentReplicasMismatch", pod=KSM_POD, deployment="payments-api")
    )

    assert sources(records) == ["rollout_history", "autoscalers", "namespace_events"]
    autoscalers = records[1].result
    assert isinstance(autoscalers, AutoscalerList)
    assert autoscalers.scale_target == "Deployment/payments-api"
    mocks.core.read_namespaced_pod.assert_not_called()


def test_stateful_set_alert_gathers_autoscalers_and_namespace_warnings() -> None:
    records, _ = gather(object_alert("KubeStatefulSetReplicasMismatch", statefulset="db"))

    assert sources(records) == ["autoscalers", "namespace_events"]
    assert "StatefulSet db" in records[0].title


def test_node_alert_gathers_node_conditions_and_events_only() -> None:
    records, mocks = gather(
        object_alert("KubeNodeNotReady", pod=KSM_POD, node="kube-triage-worker")
    )

    assert sources(records) == ["node_conditions", "node_events"]
    mocks.core.read_node.assert_called_once()
    assert mocks.core.read_node.call_args.args == ("kube-triage-worker",)
    mocks.core.read_namespaced_pod.assert_not_called()
    mocks.core.list_namespaced_event.assert_not_called()


# Pod alerts


def test_pod_of_a_job_adds_the_job_status() -> None:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    mocks.core.read_namespaced_pod.return_value = job_pod("backup-a")
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[job_pod("backup-a")])
    mocks.batch.read_namespaced_job.return_value = job("backup")

    records = gather_with(alert("KubePodCrashLooping", pod="backup-a"), clients)

    assert sources(records)[3:] == ["owner_workload", "job_status"]
    assert mocks.batch.read_namespaced_job.call_args.args == ("backup", "demo")
    mocks.batch.read_namespaced_cron_job.assert_not_called()


def test_pending_pod_adds_its_volume_claims_before_namespace_warnings() -> None:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    pending = crashloop_pod()
    assert pending.status is not None
    assert pending.spec is not None
    pending.status.phase = "Pending"
    pending.status.container_statuses = None
    pending.spec.volumes = [
        k8s.V1Volume(
            name=f"v{i}",
            persistent_volume_claim=k8s.V1PersistentVolumeClaimVolumeSource(claim_name=f"c{i}"),
        )
        for i in range(4)
    ]
    mocks.core.read_namespaced_pod.return_value = pending
    mocks.core.read_namespaced_persistent_volume_claim.return_value = claim(storage_class="")

    records = gather_with(alert("KubePodNotReady"), clients)

    assert sources(records)[-4:] == ["pvc_status", "pvc_status", "pvc_status", "namespace_events"]
    claims = [c.args[0] for c in mocks.core.read_namespaced_persistent_volume_claim.call_args_list]
    assert claims == ["c0", "c1", "c2"]


def test_evicted_pod_adds_node_conditions_and_events() -> None:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    evicted = crashloop_pod()
    assert evicted.status is not None
    evicted.status.phase = "Failed"
    evicted.status.reason = "Evicted"
    evicted.status.message = "The node was low on resource: memory."
    mocks.core.read_namespaced_pod.return_value = evicted

    records = gather_with(alert("PodEvicted"), clients)

    assert "node_conditions" in sources(records)
    assert "node_events" in sources(records)
    assert mocks.core.read_node.call_args.args == ("kube-triage-worker",)
    selector = mocks.core.list_event_for_all_namespaces.call_args.kwargs["field_selector"]
    assert selector == "involvedObject.kind=Node,involvedObject.name=kube-triage-worker"


@pytest.mark.parametrize(
    "line",
    [
        "dial tcp 10.96.14.2:5432: connect: connection refused",
        "Error: getaddrinfo ENOTFOUND db.demo.svc",
        "could not translate host name: Temporary failure in name resolution",
        "lookup orders-db on 10.96.0.10:53: no such host",
        "wget: bad address 'inventory-service:8080'",
        "wget: can't connect to remote host (10.96.229.244): Connection refused",
    ],
)
def test_connection_errors_in_the_logs_add_the_services_of_the_namespace(line: str) -> None:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    mocks.core.read_namespaced_pod_log.side_effect = None
    mocks.core.read_namespaced_pod_log.return_value = f"payments-api starting\nfatal: {line}\n"
    mocks.core.list_namespaced_service.return_value = k8s.V1ServiceList(items=[service("db")])

    records = gather_with(alert(), clients)

    services = record(records, "services")
    assert services.title == "Services in the namespace"
    assert isinstance(services.result, ServiceEndpointsList)
    assert services.result.services[0].name == "db"
    assert services.result.services[0].ready_endpoints == 0


def test_logs_without_connection_errors_add_no_services() -> None:
    records, mocks = gather(alert())

    assert "services" not in sources(records)
    mocks.core.list_namespaced_service.assert_not_called()


def test_not_ready_pod_adds_the_services_that_select_it() -> None:
    clients, mocks = make_api()
    configure_crashloop(mocks.core, mocks.apps)
    mocks.core.list_namespaced_service.return_value = k8s.V1ServiceList(
        items=[service("payments-api"), service("db")]
    )
    mocks.discovery.list_namespaced_endpoint_slice.return_value = k8s.V1EndpointSliceList(
        items=[endpoint_slice("payments-api", endpoint("payments-api-0", ready=False))]
    )

    records = gather_with(alert("PodNotReady"), clients)

    services = record(records, "services")
    assert services.title == "Services that select the pod"
    assert isinstance(services.result, ServiceEndpointsList)
    assert [s.name for s in services.result.services] == ["payments-api"]
    assert services.result.services[0].not_ready_endpoints == 1
