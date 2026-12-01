"""HorizontalPodAutoscaler tools, using the autoscaling/v2 API."""

from kubernetes.client import (
    V2HorizontalPodAutoscaler,
    V2MetricSpec,
    V2MetricStatus,
    V2MetricTarget,
    V2MetricValueStatus,
)

from kube_triage_agent.k8s.client import K8sClients
from kube_triage_agent.k8s.errors import call_api, guarded
from kube_triage_agent.k8s.models import (
    AutoscalerList,
    AutoscalerMetric,
    AutoscalerStatus,
    conditions_from,
)
from kube_triage_agent.results import ToolError

DEFAULT_AUTOSCALER_LIMIT = 20


def _describe_value(utilization: int | None, average: str | None, value: str | None) -> str | None:
    parts: list[str] = []
    if utilization is not None:
        parts.append(f"{utilization}% average utilization")
    if average is not None:
        parts.append(f"{average} average value")
    if value is not None:
        parts.append(f"{value} value")
    return ", ".join(parts) or None


def _target(target: V2MetricTarget | None) -> str | None:
    if target is None:
        return None
    return _describe_value(target.average_utilization, target.average_value, target.value)


def _current(current: V2MetricValueStatus | None) -> str | None:
    if current is None:
        return None
    return _describe_value(current.average_utilization, current.average_value, current.value)


def _spec_metric(metric: V2MetricSpec) -> AutoscalerMetric:
    """Name a metric of the spec by its source and describe its target."""
    name = "unknown"
    target: V2MetricTarget | None = None
    if metric.resource is not None:
        name, target = metric.resource.name, metric.resource.target
    elif metric.container_resource is not None:
        source = metric.container_resource
        name, target = f"{source.name} of container {source.container}", source.target
    elif metric.pods is not None:
        name, target = metric.pods.metric.name, metric.pods.target
    elif metric.object is not None:
        described = metric.object.described_object
        name = f"{metric.object.metric.name} of {described.kind}/{described.name}"
        target = metric.object.target
    elif metric.external is not None:
        name, target = metric.external.metric.name, metric.external.target
    return AutoscalerMetric(type=metric.type, name=name, target=_target(target))


def _status_metric(metric: V2MetricStatus) -> AutoscalerMetric:
    """Name a current metric the same way as _spec_metric and describe its value."""
    name = "unknown"
    current: V2MetricValueStatus | None = None
    if metric.resource is not None:
        name, current = metric.resource.name, metric.resource.current
    elif metric.container_resource is not None:
        source = metric.container_resource
        name, current = f"{source.name} of container {source.container}", source.current
    elif metric.pods is not None:
        name, current = metric.pods.metric.name, metric.pods.current
    elif metric.object is not None:
        described = metric.object.described_object
        name = f"{metric.object.metric.name} of {described.kind}/{described.name}"
        current = metric.object.current
    elif metric.external is not None:
        name, current = metric.external.metric.name, metric.external.current
    return AutoscalerMetric(type=metric.type, name=name, current=_current(current))


def _metrics(autoscaler: V2HorizontalPodAutoscaler) -> list[AutoscalerMetric]:
    """Pair each metric of the spec with its current value from the status.

    A metric without a current value is one that the autoscaler could not read.
    """
    spec = autoscaler.spec
    status = autoscaler.status
    metrics = {(m.type, m.name): m for m in (_spec_metric(item) for item in (spec.metrics or []))}
    for item in (status.current_metrics if status else None) or []:
        current = _status_metric(item)
        key = (current.type, current.name)
        if key in metrics:
            metrics[key] = metrics[key].model_copy(update={"current": current.current})
        else:
            metrics[key] = current
    return list(metrics.values())


def autoscaler_status_from(autoscaler: V2HorizontalPodAutoscaler) -> AutoscalerStatus:
    metadata = autoscaler.metadata
    spec = autoscaler.spec
    status = autoscaler.status
    target = spec.scale_target_ref
    current = status.current_replicas if status else None
    return AutoscalerStatus(
        namespace=(metadata.namespace if metadata else None) or "",
        name=(metadata.name if metadata else None) or "",
        scale_target=f"{target.kind}/{target.name}",
        min_replicas=spec.min_replicas,
        max_replicas=spec.max_replicas,
        current_replicas=current,
        desired_replicas=status.desired_replicas if status else None,
        at_max_replicas=current is not None and current >= spec.max_replicas,
        last_scale_time=status.last_scale_time if status else None,
        metrics=_metrics(autoscaler),
        conditions=conditions_from(status.conditions if status else None),
    )


@guarded
def get_autoscaler_status(
    clients: K8sClients, namespace: str, name: str, *, timeout: float | None = None
) -> AutoscalerStatus | ToolError:
    """Return the replica counts, limits, metrics, and conditions of a HorizontalPodAutoscaler."""
    autoscaler = call_api(
        f"HorizontalPodAutoscaler {namespace}/{name}",
        lambda: clients.autoscaling.read_namespaced_horizontal_pod_autoscaler(
            name, namespace, _request_timeout=timeout or clients.timeout
        ),
    )
    if isinstance(autoscaler, ToolError):
        return autoscaler
    return autoscaler_status_from(autoscaler)


@guarded
def list_autoscalers(
    clients: K8sClients,
    namespace: str,
    *,
    scale_target: str | None = None,
    limit: int = DEFAULT_AUTOSCALER_LIMIT,
    timeout: float | None = None,
) -> AutoscalerList | ToolError:
    """Return the HorizontalPodAutoscalers of a namespace.

    scale_target, such as Deployment/web, keeps only the autoscalers that scale it.
    """
    response = call_api(
        f"HorizontalPodAutoscalers in namespace {namespace}",
        lambda: clients.autoscaling.list_namespaced_horizontal_pod_autoscaler(
            namespace, _request_timeout=timeout or clients.timeout
        ),
    )
    if isinstance(response, ToolError):
        return response
    autoscalers = [autoscaler_status_from(item) for item in response.items]
    if scale_target is not None:
        autoscalers = [a for a in autoscalers if a.scale_target == scale_target]
    autoscalers.sort(key=lambda a: a.name)
    return AutoscalerList(
        namespace=namespace,
        scale_target=scale_target,
        total=len(autoscalers),
        autoscalers=autoscalers[:limit],
    )
