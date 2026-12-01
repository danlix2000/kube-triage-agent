"""Read-only Kubernetes evidence tools.

Every function takes a K8sClients bundle, applies a request timeout, and returns a
compact Pydantic model or a ToolError. None of them raise on API errors, and none of them
create, update, patch, or delete resources or read Secrets.
"""

from kube_triage_agent.k8s.autoscaling import get_autoscaler_status, list_autoscalers
from kube_triage_agent.k8s.client import K8sClients, KubeConfigError, load_clients
from kube_triage_agent.k8s.events import get_namespace_events, get_node_events, get_pod_events
from kube_triage_agent.k8s.jobs import get_cronjob_status, get_job_status
from kube_triage_agent.k8s.nodes import get_node_conditions
from kube_triage_agent.k8s.pods import get_pod_logs, get_pod_status
from kube_triage_agent.k8s.services import get_service_endpoints, list_service_endpoints
from kube_triage_agent.k8s.storage import get_pvc_status
from kube_triage_agent.k8s.workloads import get_owner_workload, get_rollout_history

__all__ = [
    "K8sClients",
    "KubeConfigError",
    "get_autoscaler_status",
    "get_cronjob_status",
    "get_job_status",
    "get_namespace_events",
    "get_node_conditions",
    "get_node_events",
    "get_owner_workload",
    "get_pod_events",
    "get_pod_logs",
    "get_pod_status",
    "get_pvc_status",
    "get_rollout_history",
    "get_service_endpoints",
    "list_autoscalers",
    "list_service_endpoints",
    "load_clients",
]
