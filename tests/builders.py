"""Builders for Kubernetes objects, mocked API clients, alerts, and reports used in tests."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import NonCallableMagicMock, create_autospec

from kubernetes import client as k8s
from kubernetes.client.exceptions import ApiException

from kube_triage_agent.agent import (
    Confidence,
    RootCauseCategory,
    SuggestedCommand,
    TriageReport,
    parse_alert,
)
from kube_triage_agent.agent.models import KeyEvidence, ReportMetadata
from kube_triage_agent.k8s import K8sClients

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def minutes_ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


# API instances whose bound methods serve as templates for autospecced mocks. Creating
# them does not contact a cluster.
_API_CLIENT = k8s.ApiClient(k8s.Configuration())
_CORE_API = k8s.CoreV1Api(_API_CLIENT)
_APPS_API = k8s.AppsV1Api(_API_CLIENT)
CORE_METHODS = (
    "read_namespaced_pod",
    "read_namespaced_pod_log",
    "list_namespaced_event",
    "read_node",
)
APPS_METHODS = (
    "read_namespaced_replica_set",
    "read_namespaced_deployment",
    "read_namespaced_stateful_set",
    "read_namespaced_daemon_set",
    "list_namespaced_replica_set",
)


def _api_mock(api: object, methods: tuple[str, ...]) -> Any:
    """Mock an API object. The listed methods check call signatures like the real client.

    Autospeccing only the methods that the tools call is much faster than autospeccing
    the whole API class, which has hundreds of methods.
    """
    mock = NonCallableMagicMock(spec_set=type(api))
    for name in methods:
        setattr(mock, name, create_autospec(getattr(api, name)))
    return mock


def make_clients(timeout: float = 7.0) -> tuple[K8sClients, Any, Any]:
    """Return clients backed by mocks of the core and apps APIs."""
    core = _api_mock(_CORE_API, CORE_METHODS)
    apps = _api_mock(_APPS_API, APPS_METHODS)
    return K8sClients(core=core, apps=apps, timeout=timeout), core, apps


def api_error(status: int, message: str, reason: str = "Error") -> ApiException:
    body = json.dumps({"kind": "Status", "status": "Failure", "message": message, "code": status})
    return ApiException(status=status, reason=reason, body=body)


def owner(kind: str, name: str, uid: str = "uid-owner") -> k8s.V1OwnerReference:
    return k8s.V1OwnerReference(
        api_version="apps/v1", kind=kind, name=name, uid=uid, controller=True
    )


def crashloop_pod(name: str = "payments-api-7fd767d755-fxhq5") -> k8s.V1Pod:
    """A pod whose container exits on start and waits in CrashLoopBackOff."""
    return k8s.V1Pod(
        metadata=k8s.V1ObjectMeta(
            name=name,
            namespace="demo",
            creation_timestamp=minutes_ago(10),
            owner_references=[owner("ReplicaSet", "payments-api-7fd767d755", "uid-rs")],
        ),
        spec=k8s.V1PodSpec(
            node_name="kube-triage-worker",
            containers=[
                k8s.V1Container(
                    name="payments-api",
                    image="busybox:1.38.0",
                    env=[
                        k8s.V1EnvVar(name="LOG_LEVEL", value="info"),
                        k8s.V1EnvVar(name="API_TOKEN", value="supersecretvalue"),
                        k8s.V1EnvVar(
                            name="DB_PASSWORD",
                            value_from=k8s.V1EnvVarSource(
                                secret_key_ref=k8s.V1SecretKeySelector(
                                    name="db-credentials", key="password"
                                )
                            ),
                        ),
                    ],
                    env_from=[
                        k8s.V1EnvFromSource(
                            config_map_ref=k8s.V1ConfigMapEnvSource(name="payments-config")
                        )
                    ],
                    ports=[k8s.V1ContainerPort(name="http", container_port=8080)],
                    resources=k8s.V1ResourceRequirements(
                        requests={"cpu": "5m", "memory": "8Mi"}, limits={"memory": "16Mi"}
                    ),
                    readiness_probe=k8s.V1Probe(
                        http_get=k8s.V1HTTPGetAction(path="/healthz", port=80),
                        period_seconds=5,
                        failure_threshold=3,
                    ),
                )
            ],
        ),
        status=k8s.V1PodStatus(
            phase="Running",
            qos_class="Burstable",
            start_time=minutes_ago(10),
            conditions=[
                k8s.V1PodCondition(type="PodScheduled", status="True"),
                k8s.V1PodCondition(
                    type="Ready",
                    status="False",
                    reason="ContainersNotReady",
                    message="containers with unready status: [payments-api]",
                ),
            ],
            container_statuses=[
                k8s.V1ContainerStatus(
                    name="payments-api",
                    image="docker.io/library/busybox:1.38.0",
                    image_id="docker.io/library/busybox@sha256:abc",
                    ready=False,
                    started=False,
                    restart_count=5,
                    state=k8s.V1ContainerState(
                        waiting=k8s.V1ContainerStateWaiting(
                            reason="CrashLoopBackOff",
                            message="back-off 2m40s restarting failed container",
                        )
                    ),
                    last_state=k8s.V1ContainerState(
                        terminated=k8s.V1ContainerStateTerminated(
                            reason="Error",
                            exit_code=1,
                            started_at=minutes_ago(3),
                            finished_at=minutes_ago(3),
                        )
                    ),
                )
            ],
        ),
    )


def oomkilled_pod() -> k8s.V1Pod:
    pod = crashloop_pod("report-generator-86f4766f68-7ps7v")
    assert pod.status is not None
    assert pod.status.container_statuses is not None
    status = pod.status.container_statuses[0]
    status.last_state = k8s.V1ContainerState(
        terminated=k8s.V1ContainerStateTerminated(reason="OOMKilled", exit_code=137)
    )
    return pod


def event(
    reason: str,
    message: str,
    *,
    last_seen: datetime | None,
    type_: str = "Warning",
    count: int | None = 1,
    kind: str = "Pod",
    name: str = "payments-api-7fd767d755-fxhq5",
    series: k8s.CoreV1EventSeries | None = None,
    event_time: datetime | None = None,
) -> k8s.CoreV1Event:
    return k8s.CoreV1Event(
        metadata=k8s.V1ObjectMeta(name=f"{name}.{reason}", namespace="demo"),
        involved_object=k8s.V1ObjectReference(kind=kind, name=name, namespace="demo"),
        reason=reason,
        message=message,
        type=type_,
        count=count,
        first_timestamp=last_seen,
        last_timestamp=last_seen,
        event_time=event_time,
        series=series,
        source=k8s.V1EventSource(component="kubelet"),
    )


def deployment(
    name: str = "payments-api", revision: str = "2", uid: str = "uid-deploy"
) -> k8s.V1Deployment:
    return k8s.V1Deployment(
        metadata=k8s.V1ObjectMeta(
            name=name,
            namespace="demo",
            uid=uid,
            creation_timestamp=minutes_ago(60),
            annotations={"deployment.kubernetes.io/revision": revision},
        ),
        spec=k8s.V1DeploymentSpec(
            replicas=1,
            selector=k8s.V1LabelSelector(match_labels={"app.kubernetes.io/name": name}),
            template=k8s.V1PodTemplateSpec(
                spec=k8s.V1PodSpec(containers=[k8s.V1Container(name=name, image="busybox:1.38.0")])
            ),
        ),
        status=k8s.V1DeploymentStatus(
            replicas=1,
            updated_replicas=1,
            unavailable_replicas=1,
            conditions=[
                k8s.V1DeploymentCondition(
                    type="Available",
                    status="False",
                    reason="MinimumReplicasUnavailable",
                    message="Deployment does not have minimum availability.",
                )
            ],
        ),
    )


def replica_set(
    name: str,
    revision: str,
    image: str,
    *,
    owner_uid: str = "uid-deploy",
    created: datetime | None = None,
    change_cause: str | None = None,
    replicas: int = 0,
) -> k8s.V1ReplicaSet:
    annotations = {"deployment.kubernetes.io/revision": revision}
    if change_cause:
        annotations["kubernetes.io/change-cause"] = change_cause
    return k8s.V1ReplicaSet(
        metadata=k8s.V1ObjectMeta(
            name=name,
            namespace="demo",
            creation_timestamp=created,
            annotations=annotations,
            owner_references=[owner("Deployment", "payments-api", owner_uid)],
        ),
        spec=k8s.V1ReplicaSetSpec(
            replicas=replicas,
            selector=k8s.V1LabelSelector(match_labels={"app.kubernetes.io/name": "payments-api"}),
            template=k8s.V1PodTemplateSpec(
                spec=k8s.V1PodSpec(containers=[k8s.V1Container(name="payments-api", image=image)])
            ),
        ),
        status=k8s.V1ReplicaSetStatus(replicas=replicas, ready_replicas=0),
    )


def configure_crashloop(core: Any, apps: Any) -> None:
    """Make the mocked APIs describe the payments-api crash loop."""
    core.read_namespaced_pod.return_value = crashloop_pod()
    core.list_namespaced_event.return_value = k8s.CoreV1EventList(
        items=[
            event(
                "BackOff",
                "Back-off restarting failed container payments-api",
                last_seen=minutes_ago(1),
                count=5,
            )
        ]
    )

    def logs(name: str, namespace: str, **kwargs: Any) -> str:
        if kwargs.get("previous"):
            raise api_error(400, 'previous terminated container "payments-api" not found')
        return (
            "payments-api starting\nfatal: required environment variable DATABASE_URL is not set\n"
        )

    core.read_namespaced_pod_log.side_effect = logs
    core.read_node.return_value = k8s.V1Node(metadata=k8s.V1ObjectMeta(name="kube-triage-worker"))
    apps.read_namespaced_replica_set.return_value = replica_set(
        "payments-api-7fd767d755", "1", "busybox:1.38.0"
    )
    apps.read_namespaced_deployment.return_value = deployment(revision="1")
    apps.list_namespaced_replica_set.return_value = k8s.V1ReplicaSetList(
        items=[replica_set("payments-api-7fd767d755", "1", "busybox:1.38.0", replicas=1)]
    )


def triage_report(raw_alert: dict[str, Any] | None = None, **metadata: Any) -> TriageReport:
    """A report for the payments-api crash loop, as the model writes it."""
    return TriageReport(
        summary="payments-api exits on start because DATABASE_URL is not set.",
        probable_root_cause="The payments-api Deployment does not define DATABASE_URL.",
        root_cause_category=RootCauseCategory.MISSING_CONFIG,
        confidence=Confidence.HIGH,
        key_evidence=[
            KeyEvidence(
                source="pod_logs",
                detail="fatal: required environment variable DATABASE_URL is not set",
            )
        ],
        remediation_steps=["Add DATABASE_URL to the payments-api container environment."],
        suggested_commands=[
            SuggestedCommand(
                command="kubectl -n demo describe deployment payments-api",
                purpose="Show the environment of the container.",
            )
        ],
        incident=parse_alert(raw_alert or alert()),
        metadata=ReportMetadata(
            generated_by="llm", llm="fake/fake", prompt_version="v1", **metadata
        ),
    )


def alert(
    alertname: str = "ContainerCrashLooping",
    pod: str | None = "payments-api-7fd767d755-fxhq5",
    **extra_labels: str,
) -> dict[str, Any]:
    """An alert as Alertmanager sends it in a webhook."""
    labels = {
        "alertname": alertname,
        "namespace": "demo",
        "container": "payments-api",
        "severity": "critical",
        "triage": "enabled",
        **extra_labels,
    }
    if pod is not None:
        labels["pod"] = pod
    return {
        "status": "firing",
        "labels": labels,
        "annotations": {"summary": "Container payments-api is crash looping."},
        "startsAt": "2026-11-30T11:58:00.123456789Z",
        "endsAt": "0001-01-01T00:00:00Z",
        "generatorURL": "http://prometheus/graph",
        "fingerprint": "3c4c7a5b6f2f1e0d",
    }
