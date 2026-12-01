"""Deterministic evidence collection for each alert type.

The core facts are gathered without the model, so that even a weak model receives them.
The plan depends on the alert name, on the labels that name the object of the alert, and
on symptoms visible in the pod status and logs, so that a manual investigation without a
known alert still collects the relevant evidence.
"""

import re
from dataclasses import dataclass

from kube_triage_agent.agent.context import ToolContext
from kube_triage_agent.agent.models import EvidenceRecord, Incident
from kube_triage_agent.k8s import (
    get_autoscaler_status,
    get_cronjob_status,
    get_job_status,
    get_namespace_events,
    get_node_conditions,
    get_node_events,
    get_owner_workload,
    get_pod_events,
    get_pod_logs,
    get_pod_status,
    get_pvc_status,
    get_rollout_history,
    list_autoscalers,
    list_service_endpoints,
)
from kube_triage_agent.k8s.models import CronJobStatus, JobStatus, OwnerWorkload, PodLogs, PodStatus
from kube_triage_agent.results import ErrorKind, ToolError

# Each family holds the alert of the triage rules of this project and the matching alert of
# the kube-prometheus-stack, so that both get the same evidence. Any other alert with a
# namespace and a pod label gets the generic pod and workload investigation, unless its
# labels name another object, as alert_subject describes.
CRASH_LOOP_ALERTS = frozenset({"ContainerCrashLooping", "KubePodCrashLooping"})
WAITING_ALERTS = frozenset({"ContainerImagePullFailing", "KubeContainerWaiting"})
MEMORY_ALERTS = frozenset({"ContainerOOMKilled"})
NOT_READY_ALERTS = frozenset({"PodNotReady", "KubePodNotReady"})
ROLLOUT_ALERTS = CRASH_LOOP_ALERTS | WAITING_ALERTS
KNOWN_ALERTS = ROLLOUT_ALERTS | MEMORY_ALERTS | NOT_READY_ALERTS

# Standard alerts of the kube-prometheus-stack about objects other than pods.
JOB_ALERTS = frozenset({"KubeJobFailed", "KubeJobNotCompleted"})
AUTOSCALER_ALERTS = frozenset({"KubeHpaMaxedOut", "KubeHpaReplicasMismatch"})
VOLUME_ALERTS = frozenset({"KubePersistentVolumeFillingUp", "KubePersistentVolumeInodesFillingUp"})
DEPLOYMENT_ALERTS = frozenset(
    {
        "KubeDeploymentReplicasMismatch",
        "KubeDeploymentRolloutStuck",
        "KubeDeploymentGenerationMismatch",
    }
)
STATEFUL_SET_ALERTS = frozenset(
    {
        "KubeStatefulSetReplicasMismatch",
        "KubeStatefulSetGenerationMismatch",
        "KubeStatefulSetUpdateNotRolledOut",
    }
)
NODE_ALERTS = frozenset(
    {
        "KubeNodeNotReady",
        "KubeNodeUnreachable",
        "KubeNodePressure",
        "KubeNodeEviction",
        "KubeNodeReadinessFlapping",
        "KubeletTooManyPods",
    }
)

NODE_LABEL = "node"
# The labels that kube-state-metrics and the kubelet use to name an object, with the kind
# of the object and its standard alerts. An alert with one of these labels and no pod label
# is about that object. So is a standard alert about the object even with a pod label,
# because an alert on a kube-state-metrics series can carry the pod label of the
# kube-state-metrics pod that exports the series.
SUBJECT_LABELS: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("job_name", "Job", JOB_ALERTS),
    ("cronjob", "CronJob", frozenset()),
    ("horizontalpodautoscaler", "HorizontalPodAutoscaler", AUTOSCALER_ALERTS),
    ("persistentvolumeclaim", "PersistentVolumeClaim", VOLUME_ALERTS),
    ("deployment", "Deployment", DEPLOYMENT_ALERTS),
    ("statefulset", "StatefulSet", STATEFUL_SET_ALERTS),
)

IMAGE_PULL_REASONS = frozenset({"ErrImagePull", "ImagePullBackOff", "InvalidImageName"})
_MISSING_PREVIOUS = frozenset({ErrorKind.NOT_FOUND, ErrorKind.INVALID_REQUEST})
# At most this many PersistentVolumeClaims of a pending pod are inspected.
_MAX_CLAIMS = 3
# Log messages that show a failed connection to another service, such as a database.
_DEPENDENCY_ERRORS = re.compile(
    r"connection refused|connection reset by peer|connection timed out|i/o timeout"
    r"|no route to host|no such host|name or service not known"
    r"|temporary failure in name resolution|unknownhostexception"
    r"|econnrefused|enotfound|eai_again|etimedout"
    r"|could not connect|couldn't connect|unable to connect|failed to connect"
    r"|upstream connect error",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AlertSubject:
    """The object that an alert is about when it is not a pod. A node has no namespace."""

    kind: str
    name: str
    namespace: str | None = None


def alert_subject(incident: Incident) -> AlertSubject | None:
    """Return the object that an alert is about, or None for a pod or namespace alert."""
    labels = incident.labels
    node = labels.get(NODE_LABEL)
    if node and incident.alert_name in NODE_ALERTS:
        return AlertSubject("Node", node)
    if incident.alert_name in KNOWN_ALERTS:
        return None
    if incident.namespace:
        for label, kind, alerts in SUBJECT_LABELS:
            name = labels.get(label)
            if name and (incident.pod is None or incident.alert_name in alerts):
                return AlertSubject(kind, name, incident.namespace)
    if node and incident.pod is None:
        return AlertSubject("Node", node)
    return None


def gather_evidence(context: ToolContext) -> list[EvidenceRecord]:
    """Run the tools that apply to the incident and return their rendered results."""
    incident = context.incident
    subject = alert_subject(incident)
    if subject is not None:
        return _gather_subject(context, subject)
    if incident.namespace is None:
        return []
    if incident.pod is None:
        return [_namespace_warnings(context, incident.namespace)]
    return _gather_pod(context, incident.namespace, incident.pod)


def _namespace_warnings(context: ToolContext, namespace: str) -> EvidenceRecord:
    return context.record(
        "namespace_events",
        "Warning events in the namespace",
        get_namespace_events(context.clients, namespace, warnings_only=True),
    )


def _node_records(context: ToolContext, node: str) -> list[EvidenceRecord]:
    clients = context.clients
    return [
        context.record("node_conditions", "Node conditions", get_node_conditions(clients, node)),
        context.record("node_events", "Node events", get_node_events(clients, node)),
    ]


def _job_records(
    context: ToolContext, namespace: str, name: str, *, with_cron_job: bool
) -> list[EvidenceRecord]:
    """The status of a Job, and with with_cron_job also the CronJob that created it."""
    clients = context.clients
    job = get_job_status(clients, namespace, name, max_log_chars=context.max_chars // 4)
    records = [context.record("job_status", f"Job {name}", job)]
    if with_cron_job and isinstance(job, JobStatus) and job.owner:
        kind, _, owner = job.owner.partition("/")
        if kind == "CronJob":
            records.append(
                context.record(
                    "cronjob_status",
                    f"CronJob {owner}",
                    get_cronjob_status(clients, namespace, owner),
                )
            )
    return records


def _cron_job_records(context: ToolContext, namespace: str, name: str) -> list[EvidenceRecord]:
    """The status of a CronJob and of its most recent failed Job."""
    cron_job = get_cronjob_status(context.clients, namespace, name)
    records = [context.record("cronjob_status", f"CronJob {name}", cron_job)]
    if isinstance(cron_job, CronJobStatus) and isinstance(cron_job.recent_jobs, list):
        failed = next((run for run in cron_job.recent_jobs if run.state == "failed"), None)
        if failed is not None:
            records += _job_records(context, namespace, failed.name, with_cron_job=False)
    return records


def _gather_subject(context: ToolContext, subject: AlertSubject) -> list[EvidenceRecord]:
    """Gather the evidence of an alert about a node or a namespaced object other than a pod."""
    namespace = subject.namespace
    if namespace is None:
        return _node_records(context, subject.name)

    clients = context.clients
    name = subject.name
    records: list[EvidenceRecord] = []
    if subject.kind == "Job":
        records += _job_records(context, namespace, name, with_cron_job=True)
    elif subject.kind == "CronJob":
        records += _cron_job_records(context, namespace, name)
    elif subject.kind == "HorizontalPodAutoscaler":
        records.append(
            context.record(
                "autoscaler_status",
                f"HorizontalPodAutoscaler {name}",
                get_autoscaler_status(clients, namespace, name),
            )
        )
    elif subject.kind == "PersistentVolumeClaim":
        records.append(
            context.record(
                "pvc_status",
                f"PersistentVolumeClaim {name}",
                get_pvc_status(clients, namespace, name),
            )
        )
    else:
        if subject.kind == "Deployment":
            records.append(
                context.record(
                    "rollout_history",
                    "Rollout history",
                    get_rollout_history(clients, namespace, name),
                )
            )
        records.append(
            context.record(
                "autoscalers",
                f"HorizontalPodAutoscalers of {subject.kind} {name}",
                list_autoscalers(clients, namespace, scale_target=f"{subject.kind}/{name}"),
            )
        )
    # Quota, scheduling, and admission failures are recorded as events on other objects,
    # such as the ReplicaSet or the pods of the workload.
    records.append(_namespace_warnings(context, namespace))
    return records


def _symptoms(status: PodStatus) -> set[str]:
    """Return the failure modes visible in the pod status."""
    found: set[str] = set()
    for container in status.containers:
        reasons = {container.state.reason}
        if container.last_termination is not None:
            reasons.add(container.last_termination.reason)
        if "OOMKilled" in reasons:
            found.add("oom")
        if reasons & IMAGE_PULL_REASONS:
            found.add("image_pull")
        if container.restart_count > 0:
            found.add("restarts")
    if status.phase == "Pending":
        found.add("pending")
    if status.reason == "Evicted":
        found.add("evicted")
    return found


def _dependency_errors(logs: list[PodLogs]) -> bool:
    """Whether a log shows a failed connection to another service."""
    return any(_DEPENDENCY_ERRORS.search(log.text) for log in logs)


def _gather_pod(context: ToolContext, namespace: str, pod: str) -> list[EvidenceRecord]:
    incident = context.incident
    clients = context.clients
    records: list[EvidenceRecord] = []
    status = get_pod_status(clients, namespace, pod)
    records.append(context.record("pod_status", "Pod status", status))
    records.append(
        context.record("pod_events", "Pod events", get_pod_events(clients, namespace, pod))
    )

    if not isinstance(status, PodStatus):
        if status.error is ErrorKind.NOT_FOUND:
            records.append(_namespace_warnings(context, namespace))
        return records

    symptoms = _symptoms(status)
    logs: list[PodLogs] = []
    containers = [c for c in status.containers if not c.init_container]
    if incident.container:
        containers = [c for c in containers if c.name == incident.container] or containers
    for container in containers:
        current = get_pod_logs(
            clients,
            namespace,
            pod,
            container=container.name,
            tail_lines=context.tail_lines,
            max_chars=context.max_chars,
        )
        records.append(context.record("pod_logs", f"Logs of container {container.name}", current))
        if isinstance(current, PodLogs):
            logs.append(current)
        if container.restart_count > 0:
            previous = get_pod_logs(
                clients,
                namespace,
                pod,
                container=container.name,
                tail_lines=context.tail_lines,
                previous=True,
                max_chars=context.max_chars,
            )
            # The previous instance is often gone: the kubelet removes old crashed
            # instances, and the API answers 400 when none exists. Leave out that
            # expected gap instead of adding noise.
            if not (isinstance(previous, ToolError) and previous.error in _MISSING_PREVIOUS):
                records.append(
                    context.record(
                        "previous_logs",
                        f"Logs of the previous instance of container {container.name}",
                        previous,
                    )
                )
            if isinstance(previous, PodLogs):
                logs.append(previous)
    if _dependency_errors(logs):
        symptoms.add("dependency")

    owner = get_owner_workload(clients, namespace, pod)
    records.append(context.record("owner_workload", "Owner workload", owner))
    workload = owner.workload if isinstance(owner, OwnerWorkload) else None
    known = incident.alert_name in KNOWN_ALERTS
    wants_rollout = incident.alert_name in ROLLOUT_ALERTS or "image_pull" in symptoms or not known
    if wants_rollout and workload is not None and workload.kind == "Deployment":
        records.append(
            context.record(
                "rollout_history",
                "Rollout history",
                get_rollout_history(clients, namespace, workload.name),
            )
        )
    if workload is not None and workload.kind == "Job":
        records += _job_records(context, namespace, workload.name, with_cron_job=False)

    out_of_memory = incident.alert_name in MEMORY_ALERTS or "oom" in symptoms
    if (out_of_memory or "evicted" in symptoms) and status.node_name:
        records += _node_records(context, status.node_name)
    if out_of_memory and context.prometheus is not None:
        records.append(
            context.record(
                "container_memory",
                "Container memory compared to its limit",
                context.prometheus.container_memory(namespace, pod),
            )
        )

    # A failed connection points to a Service of the namespace without ready endpoints. A
    # pod that is not ready is missing from the endpoints of the Services that select it.
    if "dependency" in symptoms:
        records.append(
            context.record(
                "services",
                "Services in the namespace",
                list_service_endpoints(clients, namespace),
            )
        )
    elif incident.alert_name in NOT_READY_ALERTS and status.labels:
        records.append(
            context.record(
                "services",
                "Services that select the pod",
                list_service_endpoints(clients, namespace, pod_labels=status.labels),
            )
        )

    # The causes of a pending pod, such as a volume that cannot be provisioned or a quota
    # that is exhausted, are often recorded as events on other objects in the namespace.
    if "pending" in symptoms:
        for claim in status.persistent_volume_claims[:_MAX_CLAIMS]:
            records.append(
                context.record(
                    "pvc_status",
                    f"PersistentVolumeClaim {claim}",
                    get_pvc_status(clients, namespace, claim),
                )
            )
        records.append(_namespace_warnings(context, namespace))

    if context.prometheus is not None and "restarts" in symptoms:
        records.append(
            context.record(
                "container_restarts",
                "Container restart rate",
                context.prometheus.container_restarts(namespace, pod),
            )
        )
    return records
