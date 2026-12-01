"""Service tools that report the selector of a Service and its endpoints from EndpointSlices."""

from collections.abc import Iterable, Mapping

from kubernetes.client import V1EndpointSlice, V1Service

from kube_triage_agent.k8s.client import K8sClients
from kube_triage_agent.k8s.errors import call_api, guarded
from kube_triage_agent.k8s.models import (
    ServiceEndpoint,
    ServiceEndpoints,
    ServiceEndpointsList,
    ServicePortInfo,
)
from kube_triage_agent.results import ToolError

SERVICE_NAME_LABEL = "kubernetes.io/service-name"
DEFAULT_ENDPOINT_LIMIT = 20
DEFAULT_SERVICE_LIMIT = 20
DEFAULT_LABEL_VALUE_LIMIT = 10


def selects(service: V1Service, labels: Mapping[str, str]) -> bool:
    """Whether the selector of a Service matches a pod with these labels."""
    selector = (service.spec.selector if service.spec else None) or {}
    return bool(selector) and all(labels.get(key) == value for key, value in selector.items())


def _endpoints(slices: Iterable[V1EndpointSlice]) -> list[ServiceEndpoint]:
    """Collect the endpoints of a Service across its EndpointSlices.

    A dual-stack Service has a slice for each IP family with the same pods, so an endpoint
    is counted once per target. Unset ready and serving conditions mean true, and an unset
    terminating condition means false, as the EndpointSlice API defines.
    """
    seen: set[str] = set()
    endpoints: list[ServiceEndpoint] = []
    for endpoint_slice in slices:
        for endpoint in endpoint_slice.endpoints or []:
            ref = endpoint.target_ref
            target = f"{ref.kind}/{ref.name}" if ref and ref.name else endpoint.addresses[0]
            if target in seen:
                continue
            seen.add(target)
            conditions = endpoint.conditions
            ready = conditions.ready if conditions else None
            serving = conditions.serving if conditions else None
            terminating = conditions.terminating if conditions else None
            endpoints.append(
                ServiceEndpoint(
                    target=target,
                    node_name=endpoint.node_name,
                    ready=ready is not False,
                    serving=serving is not False,
                    terminating=terminating is True,
                )
            )
    return endpoints


def _endpoint_ports(slices: Iterable[V1EndpointSlice]) -> list[str]:
    ports: list[str] = []
    for endpoint_slice in slices:
        for port in endpoint_slice.ports or []:
            text = f"{port.port}/{port.protocol or 'TCP'}"
            if port.name:
                text = f"{port.name}:{text}"
            if text not in ports:
                ports.append(text)
    return ports


def _service_endpoints(
    service: V1Service, slices: list[V1EndpointSlice], endpoint_limit: int | None
) -> ServiceEndpoints:
    """Summarize a Service. endpoint_limit None leaves out the list of endpoints."""
    metadata = service.metadata
    spec = service.spec
    endpoints = _endpoints(slices)
    ready = [e for e in endpoints if e.ready]
    terminating = [e for e in endpoints if not e.ready and e.terminating]
    not_ready = [e for e in endpoints if not e.ready and not e.terminating]
    return ServiceEndpoints(
        namespace=(metadata.namespace if metadata else None) or "",
        name=(metadata.name if metadata else None) or "",
        type=spec.type if spec else None,
        selector=dict((spec.selector if spec else None) or {}),
        external_name=spec.external_name if spec else None,
        ports=[
            ServicePortInfo(
                name=port.name,
                port=port.port,
                target_port=port.target_port,
                protocol=port.protocol,
            )
            for port in ((spec.ports if spec else None) or [])
        ],
        endpoint_ports=_endpoint_ports(slices),
        ready_endpoints=len(ready),
        not_ready_endpoints=len(not_ready),
        terminating_endpoints=len(terminating),
        # Endpoints that do not receive traffic come first, because they explain failures.
        endpoints=None
        if endpoint_limit is None
        else (not_ready + terminating + ready)[:endpoint_limit],
    )


@guarded
def get_service_endpoints(
    clients: K8sClients,
    namespace: str,
    name: str,
    *,
    endpoint_limit: int = DEFAULT_ENDPOINT_LIMIT,
    timeout: float | None = None,
) -> ServiceEndpoints | ToolError:
    """Return the selector, ports, selected pods, and endpoints of a Service.

    The number of pods that the selector matches tells a selector that matches no pod
    apart from a Service whose pods are not ready.
    """
    timeout = timeout or clients.timeout
    service = call_api(
        f"Service {namespace}/{name}",
        lambda: clients.core.read_namespaced_service(name, namespace, _request_timeout=timeout),
    )
    if isinstance(service, ToolError):
        return service
    slices = call_api(
        f"EndpointSlices of Service {namespace}/{name}",
        lambda: clients.discovery.list_namespaced_endpoint_slice(
            namespace, label_selector=f"{SERVICE_NAME_LABEL}={name}", _request_timeout=timeout
        ),
    )
    if isinstance(slices, ToolError):
        return slices
    summary = _service_endpoints(service, slices.items, endpoint_limit)
    if not summary.selector:
        return summary
    label_selector = ",".join(f"{key}={value}" for key, value in sorted(summary.selector.items()))
    pods = call_api(
        f"Pods selected by Service {namespace}/{name}",
        lambda: clients.core.list_namespaced_pod(
            namespace, label_selector=label_selector, _request_timeout=timeout
        ),
    )
    selected = pods if isinstance(pods, ToolError) else len(pods.items)
    summary = summary.model_copy(update={"selected_pods": selected})
    if selected != 0:
        return summary
    # The selector matches no pod, often because the pods carry a different value for one
    # of its keys, such as a renamed app label. The values that the pods have show that.
    keys = sorted(summary.selector)
    labeled = call_api(
        f"Pods with the selector keys of Service {namespace}/{name}",
        lambda: clients.core.list_namespaced_pod(
            namespace, label_selector=",".join(keys), _request_timeout=timeout
        ),
    )
    if isinstance(labeled, ToolError):
        return summary
    values: dict[str, list[str]] = {}
    for key in keys:
        found = {
            str(labels[key])
            for pod in labeled.items
            if (labels := (pod.metadata.labels if pod.metadata else None) or {}) and key in labels
        }
        values[key] = sorted(found)[:DEFAULT_LABEL_VALUE_LIMIT]
    return summary.model_copy(update={"pod_label_values": values})


@guarded
def list_service_endpoints(
    clients: K8sClients,
    namespace: str,
    *,
    pod_labels: Mapping[str, str] | None = None,
    limit: int = DEFAULT_SERVICE_LIMIT,
    timeout: float | None = None,
) -> ServiceEndpointsList | ToolError:
    """Return the Services of a namespace with their endpoint counts.

    pod_labels keeps only the Services whose selector matches a pod with these labels.
    Services without ready endpoints come first.
    """
    timeout = timeout or clients.timeout
    services = call_api(
        f"Services in namespace {namespace}",
        lambda: clients.core.list_namespaced_service(namespace, _request_timeout=timeout),
    )
    if isinstance(services, ToolError):
        return services
    selected: list[V1Service] = services.items
    if pod_labels is not None:
        selected = [service for service in selected if selects(service, pod_labels)]
    if not selected:
        return ServiceEndpointsList(namespace=namespace, total=0, services=[])

    slices = call_api(
        f"EndpointSlices in namespace {namespace}",
        lambda: clients.discovery.list_namespaced_endpoint_slice(
            namespace, _request_timeout=timeout
        ),
    )
    if isinstance(slices, ToolError):
        return slices
    by_service: dict[str, list[V1EndpointSlice]] = {}
    for endpoint_slice in slices.items:
        labels = (endpoint_slice.metadata.labels if endpoint_slice.metadata else None) or {}
        if service_name := labels.get(SERVICE_NAME_LABEL):
            by_service.setdefault(service_name, []).append(endpoint_slice)

    summaries = [
        _service_endpoints(
            service,
            by_service.get((service.metadata.name if service.metadata else None) or "", []),
            None,
        )
        for service in selected
    ]
    summaries.sort(key=lambda s: (s.ready_endpoints > 0, s.name))
    return ServiceEndpointsList(
        namespace=namespace, total=len(summaries), services=summaries[:limit]
    )
