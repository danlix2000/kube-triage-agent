"""Collection of all available evidence about one pod."""

from dataclasses import dataclass
from datetime import timedelta

from pydantic import BaseModel

from kube_triage_agent.config import DEFAULT_MAX_TOOL_OUTPUT_CHARS
from kube_triage_agent.k8s import (
    K8sClients,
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
    list_service_endpoints,
)
from kube_triage_agent.k8s.models import OwnerWorkload, PodStatus
from kube_triage_agent.k8s.pods import DEFAULT_TAIL_LINES
from kube_triage_agent.prometheus import PrometheusClient
from kube_triage_agent.results import ErrorKind, ToolError


@dataclass(frozen=True)
class EvidenceItem:
    """One titled tool result."""

    title: str
    result: BaseModel


def gather_pod_evidence(
    clients: K8sClients,
    namespace: str,
    pod: str,
    *,
    container: str | None = None,
    tail_lines: int = DEFAULT_TAIL_LINES,
    events_window: timedelta = timedelta(minutes=30),
    prometheus: PrometheusClient | None = None,
    max_chars: int = DEFAULT_MAX_TOOL_OUTPUT_CHARS,
) -> list[EvidenceItem]:
    """Run every evidence tool that applies to a pod and return the results in order.

    Besides the pod, its logs, and its owner, the tools cover the Job that runs the pod,
    its PersistentVolumeClaims, the Services that select it, and its node. If the pod no
    longer exists, only the tools that do not need it are run: its events, the namespace
    events, and the Prometheus metrics.
    """
    items: list[EvidenceItem] = []
    status = get_pod_status(clients, namespace, pod)
    items.append(EvidenceItem("Pod status", status))
    items.append(EvidenceItem("Pod events", get_pod_events(clients, namespace, pod)))

    pod_missing = isinstance(status, ToolError) and status.error is ErrorKind.NOT_FOUND
    if not pod_missing:
        for name, restarted in _log_targets(status, container):
            title = f"Logs of container {name}" if name else "Logs"
            items.append(
                EvidenceItem(
                    title,
                    get_pod_logs(
                        clients,
                        namespace,
                        pod,
                        container=name,
                        tail_lines=tail_lines,
                        max_chars=max_chars,
                    ),
                )
            )
            if restarted:
                items.append(
                    EvidenceItem(
                        f"{title} (previous instance)",
                        get_pod_logs(
                            clients,
                            namespace,
                            pod,
                            container=name,
                            tail_lines=tail_lines,
                            previous=True,
                            max_chars=max_chars,
                        ),
                    )
                )

        owner = get_owner_workload(clients, namespace, pod)
        items.append(EvidenceItem("Owner workload", owner))
        workload = owner.workload if isinstance(owner, OwnerWorkload) else None
        if workload is not None and workload.kind == "Deployment":
            items.append(
                EvidenceItem(
                    "Rollout history",
                    get_rollout_history(clients, namespace, workload.name),
                )
            )
        if workload is not None and workload.kind == "Job":
            items.append(
                EvidenceItem(
                    f"Job {workload.name}",
                    get_job_status(clients, namespace, workload.name, max_log_chars=max_chars // 4),
                )
            )

    if isinstance(status, PodStatus):
        for claim in status.persistent_volume_claims:
            items.append(
                EvidenceItem(
                    f"PersistentVolumeClaim {claim}", get_pvc_status(clients, namespace, claim)
                )
            )
        if status.labels:
            items.append(
                EvidenceItem(
                    "Services that select the pod",
                    list_service_endpoints(clients, namespace, pod_labels=status.labels),
                )
            )

    items.append(
        EvidenceItem(
            "Namespace events",
            get_namespace_events(clients, namespace, since=events_window),
        )
    )

    if isinstance(status, PodStatus) and status.node_name:
        items.append(
            EvidenceItem("Node conditions", get_node_conditions(clients, status.node_name))
        )
        items.append(EvidenceItem("Node events", get_node_events(clients, status.node_name)))

    if prometheus is not None:
        items.append(EvidenceItem("Container memory", prometheus.container_memory(namespace, pod)))
        items.append(
            EvidenceItem("Container restarts", prometheus.container_restarts(namespace, pod))
        )
    return items


def _log_targets(
    status: PodStatus | ToolError, container: str | None
) -> list[tuple[str | None, bool]]:
    """Return the containers to fetch logs for and whether each one has restarted."""
    if not isinstance(status, PodStatus):
        return [(container, False)]
    regular = [c for c in status.containers if not c.init_container]
    if container is not None:
        restarted = any(c.name == container and c.restart_count > 0 for c in status.containers)
        return [(container, restarted)]
    if not regular:
        return [(None, False)]
    return [(c.name, c.restart_count > 0) for c in regular]
