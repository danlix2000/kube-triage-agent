"""Compact models returned by the Kubernetes evidence tools.

The models keep only the fields that help explain a failure. Environment variables are
listed by name and source only, so their values never leave the cluster. A lookup that
supplements a result, such as the StorageClass of a claim, holds a ToolError when it
fails, so that the rest of the result is still returned.
"""

from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from kube_triage_agent.results import ToolError


class CompactModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContainerState(CompactModel):
    """The state of a container instance, such as waiting in CrashLoopBackOff."""

    state: Literal["running", "waiting", "terminated", "unknown"]
    reason: str | None = None
    message: str | None = None
    exit_code: int | None = None
    signal: int | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class Probe(CompactModel):
    """What a liveness, readiness, or startup probe checks."""

    type: Literal["http", "tcp", "exec", "grpc", "unknown"]
    port: int | str | None = None
    path: str | None = None
    command: list[str] | None = None
    initial_delay_seconds: int | None = None
    period_seconds: int | None = None
    failure_threshold: int | None = None


class ContainerPort(CompactModel):
    name: str | None = None
    container_port: int
    protocol: str | None = None


class EnvVar(CompactModel):
    """An environment variable name and where its value comes from, without the value."""

    name: str
    source: Literal["value", "configMapKeyRef", "secretKeyRef", "fieldRef", "resourceFieldRef"]
    ref: str | None = None


class EnvFrom(CompactModel):
    """A ConfigMap or Secret whose keys are loaded as environment variables."""

    kind: Literal["configMap", "secret"]
    name: str
    optional: bool | None = None


class ContainerSpec(CompactModel):
    """The parts of a container spec that commonly explain a failure."""

    ports: list[ContainerPort] = []
    requests: dict[str, str] = {}
    limits: dict[str, str] = {}
    readiness_probe: Probe | None = None
    liveness_probe: Probe | None = None
    startup_probe: Probe | None = None
    env: list[EnvVar] = []
    env_from: list[EnvFrom] = []


class ContainerInfo(CompactModel):
    """Status and spec summary of one container."""

    name: str
    init_container: bool = False
    image: str | None = None
    ready: bool = False
    started: bool | None = None
    restart_count: int = 0
    state: ContainerState
    last_termination: ContainerState | None = None
    spec: ContainerSpec | None = None


class Condition(CompactModel):
    type: str
    status: str
    reason: str | None = None
    message: str | None = None
    last_transition_time: datetime | None = None


def conditions_from(items: Iterable[Any] | None) -> list[Condition]:
    """Convert pod, node, or workload conditions from the Kubernetes client."""
    return [
        Condition(
            type=str(item.type),
            status=str(item.status),
            reason=item.reason,
            message=item.message,
            last_transition_time=getattr(item, "last_transition_time", None),
        )
        for item in items or []
    ]


class PodStatus(CompactModel):
    """Phase, conditions, and container states of a pod."""

    namespace: str
    name: str
    labels: dict[str, str] = {}
    phase: str | None = None
    reason: str | None = None
    message: str | None = None
    node_name: str | None = None
    qos_class: str | None = None
    created_at: datetime | None = None
    start_time: datetime | None = None
    deletion_requested_at: datetime | None = None
    persistent_volume_claims: list[str] = []
    conditions: list[Condition] = []
    containers: list[ContainerInfo] = []


class Event(CompactModel):
    """A Kubernetes event, with repeated occurrences folded into count."""

    type: str | None = None
    reason: str | None = None
    message: str | None = None
    object: str | None = None
    count: int = 1
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    source: str | None = None


class PodEvents(CompactModel):
    namespace: str
    pod: str
    total: int
    events: list[Event]


class NamespaceEvents(CompactModel):
    namespace: str
    since: datetime
    warnings_only: bool
    total: int
    events: list[Event]


class NodeEvents(CompactModel):
    node: str
    since: datetime
    total: int
    events: list[Event]


class PodLogs(CompactModel):
    namespace: str
    pod: str
    container: str | None = None
    previous: bool
    tail_lines: int
    line_count: int
    truncated: bool
    text: str


class WorkloadSummary(CompactModel):
    """The controller that manages a pod and its rollout state."""

    kind: str
    name: str
    desired_replicas: int | None = None
    ready_replicas: int | None = None
    updated_replicas: int | None = None
    available_replicas: int | None = None
    revision: int | None = None
    images: dict[str, str] = {}
    created_at: datetime | None = None
    conditions: list[Condition] = []


class OwnerWorkload(CompactModel):
    namespace: str
    pod: str
    owner_chain: list[str]
    replica_set: str | None = None
    workload: WorkloadSummary | None = None


class RolloutRevision(CompactModel):
    revision: int | None = None
    replica_set: str
    current: bool
    images: dict[str, str] = {}
    created_at: datetime | None = None
    change_cause: str | None = None
    desired_replicas: int | None = None
    ready_replicas: int | None = None


class RolloutHistory(CompactModel):
    namespace: str
    deployment: str
    current_revision: int | None = None
    revisions: list[RolloutRevision]


class NodeConditions(CompactModel):
    """Conditions and pressure flags of a node."""

    name: str
    ready: bool | None = None
    memory_pressure: bool = False
    disk_pressure: bool = False
    pid_pressure: bool = False
    network_unavailable: bool = False
    unschedulable: bool = False
    taints: list[str] = []
    allocatable: dict[str, str] = {}
    kubelet_version: str | None = None
    conditions: list[Condition] = []


class StorageClassSummary(CompactModel):
    """The provisioner and the binding rules of a StorageClass."""

    name: str
    provisioner: str
    is_default: bool = False
    reclaim_policy: str | None = None
    volume_binding_mode: str | None = None
    allow_volume_expansion: bool | None = None


class PersistentVolumeClaimStatus(CompactModel):
    """A PersistentVolumeClaim, its StorageClass, and the events about it."""

    namespace: str
    name: str
    phase: str | None = None
    storage_class: str | None = None
    volume_name: str | None = None
    volume_mode: str | None = None
    access_modes: list[str] = []
    requested: str | None = None
    capacity: str | None = None
    created_at: datetime | None = None
    conditions: list[Condition] = []
    storage_class_details: StorageClassSummary | ToolError | None = None
    events: list[Event] | ToolError = []


class JobPod(CompactModel):
    """A failed pod of a Job with its container states and the last lines of its logs."""

    name: str
    phase: str | None = None
    reason: str | None = None
    message: str | None = None
    node_name: str | None = None
    created_at: datetime | None = None
    containers: list[ContainerInfo] = []
    logs: list[PodLogs | ToolError] = []


class JobStatus(CompactModel):
    """Progress and conditions of a Job, with its most recent failed pods."""

    namespace: str
    name: str
    owner: str | None = None
    created_at: datetime | None = None
    start_time: datetime | None = None
    completion_time: datetime | None = None
    suspended: bool = False
    completions: int | None = None
    parallelism: int | None = None
    backoff_limit: int | None = None
    active_deadline_seconds: int | None = None
    active: int = 0
    succeeded: int = 0
    failed: int = 0
    images: dict[str, str] = {}
    conditions: list[Condition] = []
    failed_pods_total: int = 0
    failed_pods: list[JobPod] | ToolError = []
    events: list[Event] | ToolError = []


JobRunState = Literal["running", "complete", "failed", "suspended", "pending"]


class JobRun(CompactModel):
    """One Job that a CronJob created."""

    name: str
    state: JobRunState
    reason: str | None = None
    created_at: datetime | None = None
    completion_time: datetime | None = None
    active: int = 0
    succeeded: int = 0
    failed: int = 0


class CronJobStatus(CompactModel):
    """Schedule and history of a CronJob, newest Job first."""

    namespace: str
    name: str
    schedule: str
    time_zone: str | None = None
    suspended: bool = False
    concurrency_policy: str | None = None
    starting_deadline_seconds: int | None = None
    last_schedule_time: datetime | None = None
    last_successful_time: datetime | None = None
    active_jobs: list[str] = []
    recent_jobs: list[JobRun] | ToolError = []


class AutoscalerMetric(CompactModel):
    """One metric of a HorizontalPodAutoscaler, with its target and its current value."""

    type: str
    name: str
    target: str | None = None
    current: str | None = None


class AutoscalerStatus(CompactModel):
    """Replica counts, metrics, and conditions of a HorizontalPodAutoscaler."""

    namespace: str
    name: str
    scale_target: str
    min_replicas: int | None = None
    max_replicas: int
    current_replicas: int | None = None
    desired_replicas: int | None = None
    at_max_replicas: bool = False
    last_scale_time: datetime | None = None
    metrics: list[AutoscalerMetric] = []
    conditions: list[Condition] = []


class AutoscalerList(CompactModel):
    namespace: str
    scale_target: str | None = None
    total: int
    autoscalers: list[AutoscalerStatus]


class ServicePortInfo(CompactModel):
    name: str | None = None
    port: int
    target_port: int | str | None = None
    protocol: str | None = None


class ServiceEndpoint(CompactModel):
    """One endpoint of a Service and whether it receives traffic."""

    target: str | None = None
    node_name: str | None = None
    ready: bool
    serving: bool
    terminating: bool


class ServiceEndpoints(CompactModel):
    """The selector and ports of a Service and the readiness of its endpoints."""

    namespace: str
    name: str
    type: str | None = None
    selector: dict[str, str] = {}
    external_name: str | None = None
    ports: list[ServicePortInfo] = []
    endpoint_ports: list[str] = []
    ready_endpoints: int = 0
    not_ready_endpoints: int = 0
    terminating_endpoints: int = 0
    # The pods that the selector matches, which is 0 for a selector that matches no pod.
    # Left out when Services are listed, and for a Service without a selector.
    selected_pods: int | ToolError | None = None
    # When the selector matches no pod: the values that the pods of the namespace have for
    # each key of the selector, which reveal a selector that names the wrong value.
    pod_label_values: dict[str, list[str]] | None = None
    # Left out when Services are listed, to keep the list compact.
    endpoints: list[ServiceEndpoint] | None = None


class ServiceEndpointsList(CompactModel):
    """Services with their endpoint counts, Services without ready endpoints first."""

    namespace: str
    total: int
    services: list[ServiceEndpoints]
