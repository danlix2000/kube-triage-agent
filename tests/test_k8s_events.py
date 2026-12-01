"""Tests for the pod, namespace, and node event tools."""

from datetime import timedelta

from kubernetes import client as k8s

from kube_triage_agent.k8s import get_namespace_events, get_node_events, get_pod_events
from kube_triage_agent.k8s.models import NamespaceEvents, NodeEvents, PodEvents
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import NOW, api_error, event, make_clients, minutes_ago


def event_list(*events: k8s.CoreV1Event) -> k8s.CoreV1EventList:
    return k8s.CoreV1EventList(items=list(events))


def test_get_pod_events_sorts_oldest_first_and_keeps_most_recent() -> None:
    clients, core, _ = make_clients()
    core.list_namespaced_event.return_value = event_list(
        event("BackOff", "Back-off restarting failed container", last_seen=minutes_ago(1), count=7),
        event("Scheduled", "Successfully assigned", last_seen=minutes_ago(10), type_="Normal"),
        event("Pulled", "Container image already present", last_seen=minutes_ago(5)),
    )

    result = get_pod_events(clients, "demo", "payments-api-7fd767d755-fxhq5", limit=2)

    assert isinstance(result, PodEvents)
    assert result.total == 3
    assert [e.reason for e in result.events] == ["Pulled", "BackOff"]
    backoff = result.events[-1]
    assert backoff.count == 7
    assert backoff.type == "Warning"
    assert backoff.object == "Pod/payments-api-7fd767d755-fxhq5"
    assert backoff.source == "kubelet"


def test_get_pod_events_selects_events_of_the_pod() -> None:
    clients, core, _ = make_clients(timeout=4.0)
    core.list_namespaced_event.return_value = event_list()

    get_pod_events(clients, "demo", "web-1")

    call = core.list_namespaced_event.call_args
    assert call.args == ("demo",)
    assert call.kwargs["field_selector"] == "involvedObject.kind=Pod,involvedObject.name=web-1"
    assert call.kwargs["_request_timeout"] == 4.0


def test_event_times_fall_back_to_series_and_event_time() -> None:
    clients, core, _ = make_clients()
    core.list_namespaced_event.return_value = event_list(
        event(
            "Unhealthy",
            "Readiness probe failed: connection refused",
            last_seen=None,
            count=None,
            event_time=minutes_ago(8),
            series=k8s.CoreV1EventSeries(count=42, last_observed_time=minutes_ago(2)),
        ),
        event("Started", "Started container", last_seen=None, event_time=minutes_ago(4)),
    )

    result = get_pod_events(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert isinstance(result, PodEvents)
    assert [e.reason for e in result.events] == ["Started", "Unhealthy"]
    unhealthy = result.events[-1]
    assert unhealthy.count == 42
    assert unhealthy.last_seen == minutes_ago(2)
    assert unhealthy.first_seen == minutes_ago(8)


def test_get_pod_events_returns_error_result() -> None:
    clients, core, _ = make_clients()
    core.list_namespaced_event.side_effect = api_error(403, "events is forbidden", "Forbidden")

    result = get_pod_events(clients, "demo", "web-1")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.FORBIDDEN


def test_get_namespace_events_keeps_events_within_the_window() -> None:
    clients, core, _ = make_clients()
    core.list_namespaced_event.return_value = event_list(
        event("Old", "too old", last_seen=minutes_ago(90)),
        event("Recent", "recent", last_seen=minutes_ago(5), kind="Deployment", name="web"),
        event("Edge", "at the edge", last_seen=minutes_ago(30)),
    )

    result = get_namespace_events(clients, "demo", since=timedelta(minutes=30), now=NOW)

    assert isinstance(result, NamespaceEvents)
    assert [e.reason for e in result.events] == ["Edge", "Recent"]
    assert result.since == minutes_ago(30)
    assert result.events[-1].object == "Deployment/web"
    assert core.list_namespaced_event.call_args.kwargs["field_selector"] is None


def test_get_namespace_events_can_select_warnings_only() -> None:
    clients, core, _ = make_clients()
    core.list_namespaced_event.return_value = event_list()

    result = get_namespace_events(clients, "demo", warnings_only=True, now=NOW)

    assert isinstance(result, NamespaceEvents)
    assert result.warnings_only is True
    assert core.list_namespaced_event.call_args.kwargs["field_selector"] == "type=Warning"


def test_get_namespace_events_limits_to_most_recent() -> None:
    clients, core, _ = make_clients()
    core.list_namespaced_event.return_value = event_list(
        *(event(f"E{i}", "message", last_seen=minutes_ago(20 - i)) for i in range(10))
    )

    result = get_namespace_events(clients, "demo", limit=3, now=NOW)

    assert isinstance(result, NamespaceEvents)
    assert result.total == 10
    assert [e.reason for e in result.events] == ["E7", "E8", "E9"]


def test_get_node_events_selects_the_node_in_every_namespace() -> None:
    clients, core, _ = make_clients(timeout=3.0)
    core.list_event_for_all_namespaces.return_value = event_list(
        event("Old", "too old", last_seen=minutes_ago(90), kind="Node", name="worker"),
        event(
            "EvictionThresholdMet",
            "Attempting to reclaim memory",
            last_seen=minutes_ago(4),
            kind="Node",
            name="worker",
        ),
        event(
            "NodeHasInsufficientMemory",
            "Node worker status is now: NodeHasInsufficientMemory",
            last_seen=minutes_ago(6),
            type_="Normal",
            kind="Node",
            name="worker",
        ),
    )

    result = get_node_events(clients, "worker", now=NOW)

    assert isinstance(result, NodeEvents)
    assert result.node == "worker"
    assert result.since == minutes_ago(60)
    assert [e.reason for e in result.events] == [
        "NodeHasInsufficientMemory",
        "EvictionThresholdMet",
    ]
    assert result.events[-1].object == "Node/worker"
    call = core.list_event_for_all_namespaces.call_args
    assert call.kwargs["field_selector"] == "involvedObject.kind=Node,involvedObject.name=worker"
    assert call.kwargs["_request_timeout"] == 3.0
    core.list_namespaced_event.assert_not_called()


def test_get_node_events_limits_to_most_recent() -> None:
    clients, core, _ = make_clients()
    core.list_event_for_all_namespaces.return_value = event_list(
        *(event(f"E{i}", "message", last_seen=minutes_ago(20 - i), kind="Node") for i in range(6))
    )

    result = get_node_events(clients, "worker", limit=2, since=timedelta(minutes=30), now=NOW)

    assert isinstance(result, NodeEvents)
    assert result.total == 6
    assert [e.reason for e in result.events] == ["E4", "E5"]


def test_get_node_events_returns_error_result() -> None:
    clients, core, _ = make_clients()
    core.list_event_for_all_namespaces.side_effect = api_error(403, "forbidden", "Forbidden")

    result = get_node_events(clients, "worker")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.FORBIDDEN
    assert "Events for node worker" in result.message
