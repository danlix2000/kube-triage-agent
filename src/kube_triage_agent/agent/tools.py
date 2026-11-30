"""Read-only tools that the model can call during the investigation.

Every tool is bound to the namespace of the incident, so the model cannot read other
namespaces. Tool output is redacted and truncated before the model sees it.
"""

from datetime import timedelta

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field

from kube_triage_agent.agent.context import ToolContext
from kube_triage_agent.k8s import (
    get_namespace_events,
    get_node_conditions,
    get_owner_workload,
    get_pod_events,
    get_pod_logs,
    get_pod_status,
    get_rollout_history,
)
from kube_triage_agent.k8s.pods import MAX_TAIL_LINES
from kube_triage_agent.results import ErrorKind, ToolError

POD_DESCRIPTION = "Name of a pod in the namespace of the alert. Defaults to the pod of the alert."


class PodArgs(BaseModel):
    pod: str | None = Field(default=None, description=POD_DESCRIPTION)


class LogArgs(BaseModel):
    pod: str | None = Field(default=None, description=POD_DESCRIPTION)
    container: str | None = Field(
        default=None, description="Container name. Required when the pod has several containers."
    )
    previous: bool = Field(
        default=False,
        description="Read the log of the previous, crashed instance of the container.",
    )
    tail_lines: int = Field(
        default=100, ge=1, le=MAX_TAIL_LINES, description="Number of lines from the end."
    )


class DeploymentArgs(BaseModel):
    deployment: str = Field(description="Name of a Deployment in the namespace of the alert.")


class NamespaceEventArgs(BaseModel):
    minutes: int = Field(default=30, ge=1, le=360, description="How far back to look.")
    warnings_only: bool = Field(default=True, description="Return only Warning events.")


class NodeArgs(BaseModel):
    node: str = Field(description="Name of the node, as shown in the pod status.")


def build_tools(context: ToolContext) -> list[BaseTool]:
    """Return the tools for one investigation, bound to the namespace of its incident."""
    incident = context.incident
    namespace = incident.namespace or ""
    clients = context.clients

    def target(pod: str | None) -> str | None:
        return pod or incident.pod

    def missing_pod() -> str:
        error = ToolError(
            error=ErrorKind.INVALID_REQUEST,
            message="The alert names no pod. Pass the name of a pod.",
        )
        return context.render(error)

    def pod_status(pod: str | None = None) -> str:
        name = target(pod)
        return context.render(get_pod_status(clients, namespace, name)) if name else missing_pod()

    def pod_events(pod: str | None = None) -> str:
        name = target(pod)
        return context.render(get_pod_events(clients, namespace, name)) if name else missing_pod()

    def pod_logs(
        pod: str | None = None,
        container: str | None = None,
        previous: bool = False,
        tail_lines: int = 100,
    ) -> str:
        name = target(pod)
        if not name:
            return missing_pod()
        return context.render(
            get_pod_logs(
                clients,
                namespace,
                name,
                container=container or (incident.container if name == incident.pod else None),
                tail_lines=tail_lines,
                previous=previous,
                max_chars=context.max_chars,
            )
        )

    def owner_workload(pod: str | None = None) -> str:
        name = target(pod)
        return (
            context.render(get_owner_workload(clients, namespace, name)) if name else missing_pod()
        )

    def rollout_history(deployment: str) -> str:
        return context.render(get_rollout_history(clients, namespace, deployment))

    def namespace_events(minutes: int = 30, warnings_only: bool = True) -> str:
        return context.render(
            get_namespace_events(
                clients, namespace, since=timedelta(minutes=minutes), warnings_only=warnings_only
            )
        )

    def node_conditions(node: str) -> str:
        return context.render(get_node_conditions(clients, node))

    tools: list[BaseTool] = [
        StructuredTool.from_function(
            pod_status,
            name="get_pod_status",
            description="Phase, conditions, container states, restart counts, exit codes, "
            "probes, ports, resource limits, and environment variable names of a pod.",
            args_schema=PodArgs,
        ),
        StructuredTool.from_function(
            pod_events,
            name="get_pod_events",
            description="Recent Kubernetes events of a pod, oldest first.",
            args_schema=PodArgs,
        ),
        StructuredTool.from_function(
            pod_logs,
            name="get_pod_logs",
            description="The last lines of a container log, optionally of the previous instance.",
            args_schema=LogArgs,
        ),
        StructuredTool.from_function(
            owner_workload,
            name="get_owner_workload",
            description="The ReplicaSet and Deployment, StatefulSet, or DaemonSet that manages "
            "a pod, with its replica counts and conditions.",
            args_schema=PodArgs,
        ),
        StructuredTool.from_function(
            rollout_history,
            name="get_rollout_history",
            description="Recent revisions of a Deployment with images, creation times, and "
            "change causes, to correlate a failure with a recent rollout.",
            args_schema=DeploymentArgs,
        ),
        StructuredTool.from_function(
            namespace_events,
            name="get_namespace_events",
            description="Events of all objects in the namespace of the alert.",
            args_schema=NamespaceEventArgs,
        ),
        StructuredTool.from_function(
            node_conditions,
            name="get_node_conditions",
            description="Conditions, pressure flags, and taints of a node.",
            args_schema=NodeArgs,
        ),
    ]

    prometheus = context.prometheus
    if prometheus is not None:

        def container_memory(pod: str | None = None) -> str:
            name = target(pod)
            return (
                context.render(prometheus.container_memory(namespace, name))
                if name
                else missing_pod()
            )

        def container_restarts(pod: str | None = None) -> str:
            name = target(pod)
            return (
                context.render(prometheus.container_restarts(namespace, name))
                if name
                else missing_pod()
            )

        tools += [
            StructuredTool.from_function(
                container_memory,
                name="get_container_memory",
                description="Current and peak memory of each container compared to its limit.",
                args_schema=PodArgs,
            ),
            StructuredTool.from_function(
                container_restarts,
                name="get_container_restarts",
                description="Total restarts and restart rate of each container.",
                args_schema=PodArgs,
            ),
        ]
    return tools
