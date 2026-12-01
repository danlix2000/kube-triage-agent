"""Tests for the Service tools with mocked Service and EndpointSlice responses."""

from kubernetes import client as k8s

from kube_triage_agent.k8s import get_service_endpoints, list_service_endpoints
from kube_triage_agent.k8s.models import ServiceEndpoints, ServiceEndpointsList
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import api_error, endpoint, endpoint_slice, make_api, service


def test_service_counts_ready_not_ready_and_terminating_endpoints() -> None:
    clients, mocks = make_api(timeout=6.0)
    mocks.core.read_namespaced_service.return_value = service()
    mocks.discovery.list_namespaced_endpoint_slice.return_value = k8s.V1EndpointSliceList(
        items=[
            endpoint_slice(
                "db",
                endpoint("db-0"),
                endpoint("db-1", ready=False),
                endpoint("db-2", ready=False, terminating=True),
                endpoint("db-3", ready=None),
            ),
            # A dual-stack Service has a second slice with the same pods.
            endpoint_slice(
                "db", endpoint("db-0"), endpoint("db-1", ready=False), address_type="IPv6"
            ),
        ]
    )

    result = get_service_endpoints(clients, "demo", "db")

    assert isinstance(result, ServiceEndpoints)
    assert result.selector == {"app.kubernetes.io/name": "db"}
    assert [(p.port, p.target_port) for p in result.ports] == [(5432, 5432)]
    assert result.endpoint_ports == ["tcp:5432/TCP"]
    assert (result.ready_endpoints, result.not_ready_endpoints) == (2, 1)
    assert result.terminating_endpoints == 1
    assert result.endpoints is not None
    assert [e.target for e in result.endpoints] == ["Pod/db-1", "Pod/db-2", "Pod/db-0", "Pod/db-3"]
    assert result.endpoints[0].node_name == "kube-triage-worker"
    mocks.core.read_namespaced_service.assert_called_once_with("db", "demo", _request_timeout=6.0)
    slice_call = mocks.discovery.list_namespaced_endpoint_slice.call_args
    assert slice_call.args == ("demo",)
    assert slice_call.kwargs["label_selector"] == "kubernetes.io/service-name=db"


def test_service_without_endpoints_reports_zero_counts() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_service.return_value = service(selector={"app": "database"})

    result = get_service_endpoints(clients, "demo", "db")

    assert isinstance(result, ServiceEndpoints)
    assert (result.ready_endpoints, result.not_ready_endpoints) == (0, 0)
    assert result.endpoints == []


def test_missing_service_is_not_found() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_service.side_effect = api_error(404, "not found", "Not Found")

    result = get_service_endpoints(clients, "demo", "db")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.NOT_FOUND
    mocks.discovery.list_namespaced_endpoint_slice.assert_not_called()


def test_endpoint_slices_that_cannot_be_listed_return_the_error() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_service.return_value = service()
    mocks.discovery.list_namespaced_endpoint_slice.side_effect = api_error(
        403, "endpointslices.discovery.k8s.io is forbidden", "Forbidden"
    )

    result = get_service_endpoints(clients, "demo", "db")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.FORBIDDEN


def test_list_puts_services_without_ready_endpoints_first() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_service.return_value = k8s.V1ServiceList(
        items=[service("api"), service("db"), service("cache")]
    )
    mocks.discovery.list_namespaced_endpoint_slice.return_value = k8s.V1EndpointSliceList(
        items=[
            endpoint_slice("api", endpoint("api-0")),
            endpoint_slice("db", endpoint("db-0", ready=False)),
        ]
    )

    result = list_service_endpoints(clients, "demo")

    assert isinstance(result, ServiceEndpointsList)
    assert result.total == 3
    assert [(s.name, s.ready_endpoints) for s in result.services] == [
        ("cache", 0),
        ("db", 0),
        ("api", 1),
    ]
    assert all(s.endpoints is None for s in result.services)
    assert "label_selector" not in mocks.discovery.list_namespaced_endpoint_slice.call_args.kwargs


def test_list_keeps_only_services_that_select_the_pod() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_service.return_value = k8s.V1ServiceList(
        items=[
            service("payments-api", selector={"app.kubernetes.io/name": "payments-api"}),
            service("db"),
            service("external", selector={}),
        ]
    )
    mocks.discovery.list_namespaced_endpoint_slice.return_value = k8s.V1EndpointSliceList(
        items=[endpoint_slice("payments-api", endpoint("payments-api-0", ready=False))]
    )

    result = list_service_endpoints(
        clients,
        "demo",
        pod_labels={"app.kubernetes.io/name": "payments-api", "pod-template-hash": "7fd767d755"},
    )

    assert isinstance(result, ServiceEndpointsList)
    assert [s.name for s in result.services] == ["payments-api"]
    assert result.services[0].not_ready_endpoints == 1


def test_list_without_matching_services_reads_no_endpoint_slices() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_service.return_value = k8s.V1ServiceList(items=[service("db")])

    result = list_service_endpoints(clients, "demo", pod_labels={"app": "web"})

    assert isinstance(result, ServiceEndpointsList)
    assert result.total == 0
    mocks.discovery.list_namespaced_endpoint_slice.assert_not_called()


def test_list_returns_the_error_when_services_cannot_be_listed() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_service.side_effect = api_error(403, "forbidden", "Forbidden")

    result = list_service_endpoints(clients, "demo")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.FORBIDDEN


def labeled_pod(name: str, **labels: str) -> k8s.V1Pod:
    return k8s.V1Pod(metadata=k8s.V1ObjectMeta(name=name, namespace="demo", labels=labels))


def test_service_whose_selector_matches_no_pod_lists_the_values_that_pods_have() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_service.return_value = service(
        "pricing-api", selector={"app.kubernetes.io/name": "pricing-api"}
    )
    found = k8s.V1PodList(
        items=[
            labeled_pod("pricing-service-1", **{"app.kubernetes.io/name": "pricing-service"}),
            labeled_pod("pricing-service-2", **{"app.kubernetes.io/name": "pricing-service"}),
            labeled_pod("checkout-web-1", **{"app.kubernetes.io/name": "checkout-web"}),
        ]
    )
    mocks.core.list_namespaced_pod.side_effect = [k8s.V1PodList(items=[]), found]

    result = get_service_endpoints(clients, "demo", "pricing-api")

    assert isinstance(result, ServiceEndpoints)
    assert result.selected_pods == 0
    assert result.pod_label_values == {
        "app.kubernetes.io/name": ["checkout-web", "pricing-service"]
    }
    selectors = [c.kwargs["label_selector"] for c in mocks.core.list_namespaced_pod.call_args_list]
    assert selectors == ["app.kubernetes.io/name=pricing-api", "app.kubernetes.io/name"]


def test_service_with_selected_pods_reads_no_other_pods() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_service.return_value = service("db")
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(
        items=[labeled_pod("db-0", **{"app.kubernetes.io/name": "db"})]
    )

    result = get_service_endpoints(clients, "demo", "db")

    assert isinstance(result, ServiceEndpoints)
    assert result.selected_pods == 1
    assert result.pod_label_values is None
    mocks.core.list_namespaced_pod.assert_called_once()


def test_service_without_a_selector_counts_no_pods() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_service.return_value = service("external", selector={})

    result = get_service_endpoints(clients, "demo", "external")

    assert isinstance(result, ServiceEndpoints)
    assert result.selected_pods is None
    mocks.core.list_namespaced_pod.assert_not_called()


def test_pods_that_cannot_be_listed_are_reported_in_the_result() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_service.return_value = service("db")
    mocks.core.list_namespaced_pod.side_effect = api_error(403, "pods is forbidden", "Forbidden")

    result = get_service_endpoints(clients, "demo", "db")

    assert isinstance(result, ServiceEndpoints)
    assert isinstance(result.selected_pods, ToolError)
    assert result.selected_pods.error is ErrorKind.FORBIDDEN
