"""Node condition tool."""

from kubernetes.client import V1Node

from kube_triage_agent.k8s.client import K8sClients
from kube_triage_agent.k8s.errors import call_api, guarded
from kube_triage_agent.k8s.models import NodeConditions, conditions_from
from kube_triage_agent.results import ToolError

_REPORTED_RESOURCES = ("cpu", "memory", "pods", "ephemeral-storage")


@guarded
def get_node_conditions(
    clients: K8sClients, name: str, *, timeout: float | None = None
) -> NodeConditions | ToolError:
    """Return the conditions, pressure flags, and taints of a node."""
    node = call_api(
        f"Node {name}",
        lambda: clients.core.read_node(name, _request_timeout=timeout or clients.timeout),
    )
    if isinstance(node, ToolError):
        return node
    return node_conditions_from(node)


def node_conditions_from(node: V1Node) -> NodeConditions:
    status = node.status
    spec = node.spec
    conditions = conditions_from(status.conditions if status else None)
    true_types = {c.type for c in conditions if c.status == "True"}
    ready = next((c.status == "True" for c in conditions if c.type == "Ready"), None)
    allocatable = (status.allocatable if status else None) or {}
    taints = (spec.taints if spec else None) or []
    return NodeConditions(
        name=(node.metadata.name if node.metadata else None) or "",
        ready=ready,
        memory_pressure="MemoryPressure" in true_types,
        disk_pressure="DiskPressure" in true_types,
        pid_pressure="PIDPressure" in true_types,
        network_unavailable="NetworkUnavailable" in true_types,
        unschedulable=bool(spec.unschedulable) if spec else False,
        taints=[
            f"{t.key}={t.value}:{t.effect}" if t.value else f"{t.key}:{t.effect}" for t in taints
        ],
        allocatable={k: str(v) for k, v in allocatable.items() if k in _REPORTED_RESOURCES},
        kubelet_version=status.node_info.kubelet_version if status and status.node_info else None,
        conditions=conditions,
    )
