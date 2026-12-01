"""Event tools for a single pod, a whole namespace, and a node."""

from datetime import UTC, datetime, timedelta

from kubernetes.client import CoreV1Event

from kube_triage_agent.k8s.client import K8sClients
from kube_triage_agent.k8s.errors import call_api, guarded
from kube_triage_agent.k8s.models import Event, NamespaceEvents, NodeEvents, PodEvents
from kube_triage_agent.results import ToolError

DEFAULT_POD_EVENT_LIMIT = 20
DEFAULT_NAMESPACE_EVENT_LIMIT = 50
DEFAULT_NODE_EVENT_LIMIT = 20
DEFAULT_EVENT_WINDOW = timedelta(minutes=30)
# The API server keeps events for an hour by default, so this window covers all of them.
DEFAULT_NODE_EVENT_WINDOW = timedelta(minutes=60)
_EPOCH = datetime.min.replace(tzinfo=UTC)


def _last_seen(event: CoreV1Event) -> datetime | None:
    """Return when an event last occurred, across the old and new event formats."""
    if event.series is not None and event.series.last_observed_time is not None:
        return event.series.last_observed_time
    return (
        event.last_timestamp
        or event.event_time
        or (event.metadata.creation_timestamp if event.metadata else None)
    )


def to_event(event: CoreV1Event) -> Event:
    involved = event.involved_object
    source = event.reporting_component or (event.source.component if event.source else None)
    count = event.series.count if event.series is not None else event.count
    return Event(
        type=event.type,
        reason=event.reason,
        message=event.message.strip() if event.message else None,
        object=f"{involved.kind}/{involved.name}" if involved.kind and involved.name else None,
        count=count or 1,
        first_seen=event.first_timestamp or event.event_time,
        last_seen=_last_seen(event),
        source=source or None,
    )


def _chronological(events: list[CoreV1Event]) -> list[Event]:
    converted = [to_event(event) for event in events]
    return sorted(converted, key=lambda event: event.last_seen or _EPOCH)


def _object_selector(kind: str, name: str) -> str:
    return f"involvedObject.kind={kind},involvedObject.name={name}"


def object_events(
    clients: K8sClients, namespace: str, kind: str, name: str, timeout: float | None = None
) -> list[Event] | ToolError:
    """Return the events about one object in a namespace, oldest first, or a ToolError."""
    response = call_api(
        f"Events for {kind} {namespace}/{name}",
        lambda: clients.core.list_namespaced_event(
            namespace,
            field_selector=_object_selector(kind, name),
            _request_timeout=timeout or clients.timeout,
        ),
    )
    if isinstance(response, ToolError):
        return response
    return _chronological(response.items)


@guarded
def get_pod_events(
    clients: K8sClients,
    namespace: str,
    name: str,
    *,
    limit: int = DEFAULT_POD_EVENT_LIMIT,
    timeout: float | None = None,
) -> PodEvents | ToolError:
    """Return the most recent events about a pod, oldest first."""
    events = object_events(clients, namespace, "Pod", name, timeout)
    if isinstance(events, ToolError):
        return events
    return PodEvents(namespace=namespace, pod=name, total=len(events), events=events[-limit:])


@guarded
def get_namespace_events(
    clients: K8sClients,
    namespace: str,
    *,
    since: timedelta = DEFAULT_EVENT_WINDOW,
    warnings_only: bool = False,
    limit: int = DEFAULT_NAMESPACE_EVENT_LIMIT,
    now: datetime | None = None,
    timeout: float | None = None,
) -> NamespaceEvents | ToolError:
    """Return the events in a namespace that occurred within the time window, oldest first."""
    cutoff = (now or datetime.now(UTC)) - since
    response = call_api(
        f"Events in namespace {namespace}",
        lambda: clients.core.list_namespaced_event(
            namespace,
            field_selector="type=Warning" if warnings_only else None,
            _request_timeout=timeout or clients.timeout,
        ),
    )
    if isinstance(response, ToolError):
        return response
    events = [
        event
        for event in _chronological(response.items)
        if event.last_seen is not None and event.last_seen >= cutoff
    ]
    return NamespaceEvents(
        namespace=namespace,
        since=cutoff,
        warnings_only=warnings_only,
        total=len(events),
        events=events[-limit:],
    )


@guarded
def get_node_events(
    clients: K8sClients,
    name: str,
    *,
    since: timedelta = DEFAULT_NODE_EVENT_WINDOW,
    limit: int = DEFAULT_NODE_EVENT_LIMIT,
    now: datetime | None = None,
    timeout: float | None = None,
) -> NodeEvents | ToolError:
    """Return the events about a node within the time window, oldest first.

    A node is not namespaced, and the kubelet and the node controller record its events in
    the default namespace, so the events are selected by the node in every namespace.
    """
    cutoff = (now or datetime.now(UTC)) - since
    response = call_api(
        f"Events for node {name}",
        lambda: clients.core.list_event_for_all_namespaces(
            field_selector=_object_selector("Node", name),
            _request_timeout=timeout or clients.timeout,
        ),
    )
    if isinstance(response, ToolError):
        return response
    events = [
        event
        for event in _chronological(response.items)
        if event.last_seen is not None and event.last_seen >= cutoff
    ]
    return NodeEvents(node=name, since=cutoff, total=len(events), events=events[-limit:])
