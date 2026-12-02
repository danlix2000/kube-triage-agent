"""Builders for Kubernetes objects, mocked API clients, alerts, and reports used in tests."""

import dataclasses
import json
from collections.abc import Mapping
from dataclasses import dataclass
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
from kube_triage_agent.evaluation import ClusterError, NamespaceInUseError, Scenario
from kube_triage_agent.k8s import K8sClients

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def minutes_ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


# API instances whose bound methods serve as templates for autospecced mocks. Creating
# them does not contact a cluster.
_API_CLIENT = k8s.ApiClient(k8s.Configuration())
_CORE_API = k8s.CoreV1Api(_API_CLIENT)
_APPS_API = k8s.AppsV1Api(_API_CLIENT)
_BATCH_API = k8s.BatchV1Api(_API_CLIENT)
_AUTOSCALING_API = k8s.AutoscalingV2Api(_API_CLIENT)
_STORAGE_API = k8s.StorageV1Api(_API_CLIENT)
_DISCOVERY_API = k8s.DiscoveryV1Api(_API_CLIENT)
CORE_METHODS = (
    "read_namespaced_pod",
    "read_namespaced_pod_log",
    "list_namespaced_event",
    "list_event_for_all_namespaces",
    "read_node",
    "list_namespaced_pod",
    "read_namespaced_persistent_volume_claim",
    "read_namespaced_service",
    "list_namespaced_service",
)
APPS_METHODS = (
    "read_namespaced_replica_set",
    "read_namespaced_deployment",
    "read_namespaced_stateful_set",
    "read_namespaced_daemon_set",
    "list_namespaced_replica_set",
)
BATCH_METHODS = ("read_namespaced_job", "read_namespaced_cron_job", "list_namespaced_job")
AUTOSCALING_METHODS = (
    "read_namespaced_horizontal_pod_autoscaler",
    "list_namespaced_horizontal_pod_autoscaler",
)
STORAGE_METHODS = ("read_storage_class",)
DISCOVERY_METHODS = ("list_namespaced_endpoint_slice",)


def _api_mock(api: object, methods: tuple[str, ...]) -> Any:
    """Mock an API object. The listed methods check call signatures like the real client.

    Autospeccing only the methods that the tools call is much faster than autospeccing
    the whole API class, which has hundreds of methods.
    """
    mock = NonCallableMagicMock(spec_set=type(api))
    for name in methods:
        setattr(mock, name, create_autospec(getattr(api, name)))
    return mock


@dataclass(frozen=True)
class ApiMocks:
    """The mocked API objects behind a K8sClients bundle."""

    core: Any
    apps: Any
    batch: Any
    autoscaling: Any
    storage: Any
    discovery: Any


def make_api(timeout: float = 7.0) -> tuple[K8sClients, ApiMocks]:
    """Return clients backed by mocks of every API, and the mocks.

    The list methods that only the newer tools call answer with empty lists, like a
    namespace without such objects, so that tests of other tools need not configure them.
    """
    mocks = ApiMocks(
        core=_api_mock(_CORE_API, CORE_METHODS),
        apps=_api_mock(_APPS_API, APPS_METHODS),
        batch=_api_mock(_BATCH_API, BATCH_METHODS),
        autoscaling=_api_mock(_AUTOSCALING_API, AUTOSCALING_METHODS),
        storage=_api_mock(_STORAGE_API, STORAGE_METHODS),
        discovery=_api_mock(_DISCOVERY_API, DISCOVERY_METHODS),
    )
    mocks.core.list_event_for_all_namespaces.return_value = k8s.CoreV1EventList(items=[])
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(items=[])
    mocks.core.list_namespaced_service.return_value = k8s.V1ServiceList(items=[])
    mocks.batch.list_namespaced_job.return_value = k8s.V1JobList(items=[])
    mocks.autoscaling.list_namespaced_horizontal_pod_autoscaler.return_value = (
        k8s.V2HorizontalPodAutoscalerList(items=[])
    )
    mocks.discovery.list_namespaced_endpoint_slice.return_value = k8s.V1EndpointSliceList(items=[])
    clients = K8sClients(
        core=mocks.core,
        apps=mocks.apps,
        batch=mocks.batch,
        autoscaling=mocks.autoscaling,
        storage=mocks.storage,
        discovery=mocks.discovery,
        timeout=timeout,
    )
    return clients, mocks


def make_clients(timeout: float = 7.0) -> tuple[K8sClients, Any, Any]:
    """Return clients backed by mocks, and the mocks of the core and apps APIs."""
    clients, mocks = make_api(timeout)
    return clients, mocks.core, mocks.apps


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
            labels={"app.kubernetes.io/name": "payments-api", "pod-template-hash": "7fd767d755"},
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


def job_pod(
    name: str,
    *,
    job_uid: str = "uid-job",
    phase: str = "Failed",
    exit_code: int | None = 1,
    restarted: bool = False,
    created: datetime | None = None,
) -> k8s.V1Pod:
    """A pod of the backup Job. exit_code None leaves its container without a termination."""
    terminated = (
        k8s.V1ContainerState(
            terminated=k8s.V1ContainerStateTerminated(reason="Error", exit_code=exit_code)
        )
        if exit_code is not None
        else None
    )
    status = k8s.V1ContainerStatus(
        name="backup",
        image="busybox:1.38.0",
        image_id="",
        ready=False,
        restart_count=1 if restarted else 0,
        state=k8s.V1ContainerState(running=k8s.V1ContainerStateRunning())
        if restarted
        else terminated,
        last_state=terminated if restarted else None,
    )
    return k8s.V1Pod(
        metadata=k8s.V1ObjectMeta(
            name=name,
            namespace="demo",
            creation_timestamp=created,
            labels={"batch.kubernetes.io/controller-uid": job_uid},
            owner_references=[
                k8s.V1OwnerReference(
                    api_version="batch/v1", kind="Job", name="backup", uid=job_uid, controller=True
                )
            ],
        ),
        spec=k8s.V1PodSpec(
            node_name="kube-triage-worker",
            restart_policy="OnFailure" if restarted else "Never",
            containers=[k8s.V1Container(name="backup", image="busybox:1.38.0")],
        ),
        status=k8s.V1PodStatus(phase=phase, container_statuses=[status]),
    )


def job(
    name: str = "backup-29000000",
    *,
    uid: str = "uid-job",
    cron_job: str | None = "backup",
    failed: int = 3,
    condition: tuple[str, str, str] | None = (
        "Failed",
        "BackoffLimitExceeded",
        "Job has reached the specified backoff limit",
    ),
    created: datetime | None = None,
    active: int = 0,
) -> k8s.V1Job:
    owners = (
        [
            k8s.V1OwnerReference(
                api_version="batch/v1",
                kind="CronJob",
                name=cron_job,
                uid="uid-cron",
                controller=True,
            )
        ]
        if cron_job
        else None
    )
    conditions = (
        [
            k8s.V1JobCondition(
                type=condition[0], status="True", reason=condition[1], message=condition[2]
            )
        ]
        if condition
        else None
    )
    return k8s.V1Job(
        metadata=k8s.V1ObjectMeta(
            name=name,
            namespace="demo",
            uid=uid,
            creation_timestamp=created or minutes_ago(30),
            owner_references=owners,
        ),
        spec=k8s.V1JobSpec(
            backoff_limit=2,
            completions=1,
            parallelism=1,
            selector=k8s.V1LabelSelector(match_labels={"batch.kubernetes.io/controller-uid": uid}),
            template=k8s.V1PodTemplateSpec(
                spec=k8s.V1PodSpec(
                    restart_policy="Never",
                    containers=[k8s.V1Container(name="backup", image="busybox:1.38.0")],
                )
            ),
        ),
        status=k8s.V1JobStatus(
            active=active, failed=failed, start_time=minutes_ago(30), conditions=conditions
        ),
    )


def cron_job(name: str = "backup", uid: str = "uid-cron") -> k8s.V1CronJob:
    return k8s.V1CronJob(
        metadata=k8s.V1ObjectMeta(name=name, namespace="demo", uid=uid),
        spec=k8s.V1CronJobSpec(
            schedule="*/30 * * * *",
            concurrency_policy="Forbid",
            job_template=k8s.V1JobTemplateSpec(
                spec=k8s.V1JobSpec(template=k8s.V1PodTemplateSpec())
            ),
        ),
        status=k8s.V1CronJobStatus(
            last_schedule_time=minutes_ago(30), last_successful_time=minutes_ago(600)
        ),
    )


def claim(
    name: str = "data", *, phase: str = "Pending", storage_class: str | None = "fast"
) -> k8s.V1PersistentVolumeClaim:
    return k8s.V1PersistentVolumeClaim(
        metadata=k8s.V1ObjectMeta(name=name, namespace="demo", creation_timestamp=minutes_ago(5)),
        spec=k8s.V1PersistentVolumeClaimSpec(
            access_modes=["ReadWriteOnce"],
            storage_class_name=storage_class,
            volume_mode="Filesystem",
            resources=k8s.V1VolumeResourceRequirements(requests={"storage": "1Gi"}),
        ),
        status=k8s.V1PersistentVolumeClaimStatus(phase=phase),
    )


def autoscaler(
    name: str = "web",
    *,
    target: str = "web",
    current: int = 10,
    desired: int = 10,
    max_replicas: int = 10,
) -> k8s.V2HorizontalPodAutoscaler:
    return k8s.V2HorizontalPodAutoscaler(
        metadata=k8s.V1ObjectMeta(name=name, namespace="demo"),
        spec=k8s.V2HorizontalPodAutoscalerSpec(
            min_replicas=2,
            max_replicas=max_replicas,
            scale_target_ref=k8s.V2CrossVersionObjectReference(
                api_version="apps/v1", kind="Deployment", name=target
            ),
            metrics=[
                k8s.V2MetricSpec(
                    type="Resource",
                    resource=k8s.V2ResourceMetricSource(
                        name="cpu",
                        target=k8s.V2MetricTarget(type="Utilization", average_utilization=70),
                    ),
                )
            ],
        ),
        status=k8s.V2HorizontalPodAutoscalerStatus(
            current_replicas=current,
            desired_replicas=desired,
            current_metrics=[
                k8s.V2MetricStatus(
                    type="Resource",
                    resource=k8s.V2ResourceMetricStatus(
                        name="cpu",
                        current=k8s.V2MetricValueStatus(
                            average_utilization=180, average_value="900m"
                        ),
                    ),
                )
            ],
            conditions=[
                k8s.V2HorizontalPodAutoscalerCondition(
                    type="ScalingLimited",
                    status="True",
                    reason="TooManyReplicas",
                    message="the desired replica count is more than the maximum replica count",
                )
            ],
        ),
    )


def service(name: str = "db", selector: dict[str, str] | None = None) -> k8s.V1Service:
    return k8s.V1Service(
        metadata=k8s.V1ObjectMeta(name=name, namespace="demo"),
        spec=k8s.V1ServiceSpec(
            type="ClusterIP",
            selector={"app.kubernetes.io/name": name} if selector is None else selector,
            ports=[k8s.V1ServicePort(name="tcp", port=5432, target_port=5432, protocol="TCP")],
        ),
    )


def endpoint(pod: str, *, ready: bool | None = True, terminating: bool | None = None) -> Any:
    return k8s.V1Endpoint(
        addresses=["10.244.1.7"],
        node_name="kube-triage-worker",
        target_ref=k8s.V1ObjectReference(kind="Pod", name=pod, namespace="demo"),
        conditions=k8s.V1EndpointConditions(ready=ready, serving=ready, terminating=terminating),
    )


def endpoint_slice(
    service_name: str, *endpoints: Any, address_type: str = "IPv4"
) -> k8s.V1EndpointSlice:
    return k8s.V1EndpointSlice(
        metadata=k8s.V1ObjectMeta(
            name=f"{service_name}-{address_type.lower()}",
            namespace="demo",
            labels={"kubernetes.io/service-name": service_name},
        ),
        address_type=address_type,
        endpoints=list(endpoints),
        ports=[k8s.DiscoveryV1EndpointPort(name="tcp", port=5432, protocol="TCP")],
    )


def eval_scenario(
    name: str = "crashloop",
    *,
    alert: str = "ContainerCrashLooping",
    workload: str = "payments-api",
    categories: tuple[RootCauseCategory, ...] = (RootCauseCategory.MISSING_CONFIG,),
    key_facts: tuple[str, ...] = ("DATABASE_URL",),
    alert_labels: dict[str, str] | None = None,
) -> Scenario:
    """A scenario of the evaluation with one Deployment in the demo namespace."""
    return Scenario(
        name=name,
        workload=workload,
        alert=alert,
        acceptable_categories=categories,
        key_facts=key_facts,
        alert_labels=alert_labels or {},
        documents=(
            {
                "apiVersion": "apps/v1",
                "kind": "Deployment",
                "metadata": {"name": workload, "namespace": "demo"},
            },
        ),
    )


def chaos_eval_scenario(name: str = "container-kill") -> Scenario:
    """A chaos scenario whose PodChaos kills the payments-api container of its demo app."""
    experiment = {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": "PodChaos",
        "metadata": {"name": "kill-payments-api", "namespace": "demo"},
        "spec": {"action": "container-kill", "containerNames": ["payments-api"]},
    }
    return dataclasses.replace(eval_scenario(name), experiment=(experiment,))


def available_deployment(name: str = "payments-api", available: int = 1) -> k8s.V1Deployment:
    """A Deployment of one replica whose current generation has the given available replicas."""
    item = deployment(name)
    assert item.metadata is not None
    assert item.status is not None
    item.metadata.generation = 2
    item.status.observed_generation = 2
    item.status.available_replicas = available
    return item


class FakeCluster:
    """A ScenarioCluster that records its calls instead of running kubectl.

    fail names the step that raises: prepare raises NamespaceInUseError, and apply, check,
    remove, and teardown raise ClusterError. fail_apply_after lets that many apply calls
    succeed before apply raises.
    """

    def __init__(self, fail: str | None = None, *, fail_apply_after: int = 0) -> None:
        self.fail = fail
        self.fail_apply_after = fail_apply_after
        self.calls: list[tuple[str, str]] = []
        self.manifests: list[str] = []
        self.annotations: list[dict[str, str]] = []

    def _step(self, step: str, namespace: str) -> None:
        self.calls.append((step, namespace))
        if self.fail == "prepare" and step == "prepare":
            raise NamespaceInUseError(f"The namespace {namespace} exists.")
        if step == "apply" and self.fail == "apply":
            applied = sum(call[0] == "apply" for call in self.calls)
            if applied > self.fail_apply_after:
                raise ClusterError("kubectl apply failed")
            return
        if self.fail == step:
            raise ClusterError(f"kubectl {step} failed")

    def prepare(self, namespace: str) -> None:
        self._step("prepare", namespace)

    def apply(
        self, namespace: str, manifest: str, *, annotations: Mapping[str, str] | None = None
    ) -> None:
        self.manifests.append(manifest)
        self.annotations.append(dict(annotations or {}))
        self._step("apply", namespace)

    def check(self, namespace: str, manifest: str) -> None:
        self._step("check", namespace)

    def remove(self, namespace: str, manifest: str) -> None:
        self.manifests.append(manifest)
        self._step("remove", namespace)

    def teardown(self, namespace: str) -> None:
        self._step("teardown", namespace)
