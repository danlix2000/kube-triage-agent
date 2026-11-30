"""Deterministic evidence collection for each alert type.

The core facts are gathered without the model, so that even a weak model receives them.
The plan depends on the alert name and on symptoms visible in the pod status, so that a
manual investigation without a known alert still collects the relevant evidence.
"""

from kube_triage_agent.agent.context import ToolContext
from kube_triage_agent.agent.models import EvidenceRecord
from kube_triage_agent.k8s import (
    get_namespace_events,
    get_node_conditions,
    get_owner_workload,
    get_pod_events,
    get_pod_logs,
    get_pod_status,
    get_rollout_history,
)
from kube_triage_agent.k8s.models import OwnerWorkload, PodStatus
from kube_triage_agent.results import ErrorKind, ToolError

# Each family holds the alert of the triage rules of this project and the matching alert of
# the kube-prometheus-stack, so that both get the same evidence. Any other alert with a
# namespace and a pod label gets the generic pod and workload investigation.
CRASH_LOOP_ALERTS = frozenset({"ContainerCrashLooping", "KubePodCrashLooping"})
WAITING_ALERTS = frozenset({"ContainerImagePullFailing", "KubeContainerWaiting"})
MEMORY_ALERTS = frozenset({"ContainerOOMKilled"})
NOT_READY_ALERTS = frozenset({"PodNotReady", "KubePodNotReady"})
ROLLOUT_ALERTS = CRASH_LOOP_ALERTS | WAITING_ALERTS
KNOWN_ALERTS = ROLLOUT_ALERTS | MEMORY_ALERTS | NOT_READY_ALERTS
IMAGE_PULL_REASONS = frozenset({"ErrImagePull", "ImagePullBackOff", "InvalidImageName"})
_MISSING_PREVIOUS = frozenset({ErrorKind.NOT_FOUND, ErrorKind.INVALID_REQUEST})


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
    return found


def gather_evidence(context: ToolContext) -> list[EvidenceRecord]:
    """Run the tools that apply to the incident and return their rendered results."""
    incident = context.incident
    clients = context.clients
    namespace = incident.namespace
    if namespace is None:
        return []
    if incident.pod is None:
        return [
            context.record(
                "namespace_events",
                "Warning events in the namespace",
                get_namespace_events(clients, namespace, warnings_only=True),
            )
        ]

    pod = incident.pod
    records: list[EvidenceRecord] = []
    status = get_pod_status(clients, namespace, pod)
    records.append(context.record("pod_status", "Pod status", status))
    records.append(
        context.record("pod_events", "Pod events", get_pod_events(clients, namespace, pod))
    )

    if not isinstance(status, PodStatus):
        if status.error is ErrorKind.NOT_FOUND:
            records.append(
                context.record(
                    "namespace_events",
                    "Warning events in the namespace",
                    get_namespace_events(clients, namespace, warnings_only=True),
                )
            )
        return records

    symptoms = _symptoms(status)
    containers = [c for c in status.containers if not c.init_container]
    if incident.container:
        containers = [c for c in containers if c.name == incident.container] or containers
    for container in containers:
        records.append(
            context.record(
                "pod_logs",
                f"Logs of container {container.name}",
                get_pod_logs(
                    clients,
                    namespace,
                    pod,
                    container=container.name,
                    tail_lines=context.tail_lines,
                    max_chars=context.max_chars,
                ),
            )
        )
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

    owner = get_owner_workload(clients, namespace, pod)
    records.append(context.record("owner_workload", "Owner workload", owner))
    known = incident.alert_name in KNOWN_ALERTS
    wants_rollout = incident.alert_name in ROLLOUT_ALERTS or "image_pull" in symptoms or not known
    if (
        wants_rollout
        and isinstance(owner, OwnerWorkload)
        and owner.workload is not None
        and owner.workload.kind == "Deployment"
    ):
        records.append(
            context.record(
                "rollout_history",
                "Rollout history",
                get_rollout_history(clients, namespace, owner.workload.name),
            )
        )

    if incident.alert_name in MEMORY_ALERTS or "oom" in symptoms:
        if status.node_name:
            records.append(
                context.record(
                    "node_conditions",
                    "Node conditions",
                    get_node_conditions(clients, status.node_name),
                )
            )
        if context.prometheus is not None:
            records.append(
                context.record(
                    "container_memory",
                    "Container memory compared to its limit",
                    context.prometheus.container_memory(namespace, pod),
                )
            )

    # The causes of a pending pod, such as a volume that cannot be provisioned or a quota
    # that is exhausted, are often recorded as events on other objects in the namespace.
    if "pending" in symptoms:
        records.append(
            context.record(
                "namespace_events",
                "Warning events in the namespace",
                get_namespace_events(clients, namespace, warnings_only=True),
            )
        )

    if context.prometheus is not None and "restarts" in symptoms:
        records.append(
            context.record(
                "container_restarts",
                "Container restart rate",
                context.prometheus.container_restarts(namespace, pod),
            )
        )
    return records
