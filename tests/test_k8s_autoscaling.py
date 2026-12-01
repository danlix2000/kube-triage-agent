"""Tests for the HorizontalPodAutoscaler tools with mocked Kubernetes API responses."""

from kubernetes import client as k8s

from kube_triage_agent.k8s import get_autoscaler_status, list_autoscalers
from kube_triage_agent.k8s.models import AutoscalerList, AutoscalerMetric, AutoscalerStatus
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import api_error, autoscaler, make_api


def test_autoscaler_at_its_maximum_reports_replicas_metrics_and_conditions() -> None:
    clients, mocks = make_api(timeout=5.0)
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.return_value = autoscaler()

    result = get_autoscaler_status(clients, "demo", "web")

    assert isinstance(result, AutoscalerStatus)
    assert result.scale_target == "Deployment/web"
    assert (result.min_replicas, result.max_replicas) == (2, 10)
    assert (result.current_replicas, result.desired_replicas) == (10, 10)
    assert result.at_max_replicas is True
    assert result.metrics == [
        AutoscalerMetric(
            type="Resource",
            name="cpu",
            target="70% average utilization",
            current="180% average utilization, 900m average value",
        )
    ]
    limited = result.conditions[0]
    assert (limited.type, limited.reason) == ("ScalingLimited", "TooManyReplicas")
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.assert_called_once_with(
        "web", "demo", _request_timeout=5.0
    )


def test_autoscaler_names_every_metric_source_and_marks_unread_metrics() -> None:
    clients, mocks = make_api()
    hpa = autoscaler(current=3, desired=4)
    assert hpa.spec is not None
    assert hpa.status is not None
    hpa.spec.metrics = [
        k8s.V2MetricSpec(
            type="Pods",
            pods=k8s.V2PodsMetricSource(
                metric=k8s.V2MetricIdentifier(name="requests_per_second"),
                target=k8s.V2MetricTarget(type="AverageValue", average_value="100"),
            ),
        ),
        k8s.V2MetricSpec(
            type="Object",
            object=k8s.V2ObjectMetricSource(
                described_object=k8s.V2CrossVersionObjectReference(kind="Ingress", name="web"),
                metric=k8s.V2MetricIdentifier(name="hits"),
                target=k8s.V2MetricTarget(type="Value", value="2k"),
            ),
        ),
        k8s.V2MetricSpec(
            type="External",
            external=k8s.V2ExternalMetricSource(
                metric=k8s.V2MetricIdentifier(name="queue_depth"),
                target=k8s.V2MetricTarget(type="Value", value="30"),
            ),
        ),
        k8s.V2MetricSpec(
            type="ContainerResource",
            container_resource=k8s.V2ContainerResourceMetricSource(
                name="memory",
                container="app",
                target=k8s.V2MetricTarget(type="Utilization", average_utilization=80),
            ),
        ),
    ]
    hpa.status.current_metrics = [
        k8s.V2MetricStatus(
            type="Pods",
            pods=k8s.V2PodsMetricStatus(
                metric=k8s.V2MetricIdentifier(name="requests_per_second"),
                current=k8s.V2MetricValueStatus(average_value="250"),
            ),
        ),
        k8s.V2MetricStatus(
            type="External",
            external=k8s.V2ExternalMetricStatus(
                metric=k8s.V2MetricIdentifier(name="queue_depth"),
                current=k8s.V2MetricValueStatus(value="12"),
            ),
        ),
        k8s.V2MetricStatus(
            type="ContainerResource",
            container_resource=k8s.V2ContainerResourceMetricStatus(
                name="memory",
                container="app",
                current=k8s.V2MetricValueStatus(average_utilization=40),
            ),
        ),
        k8s.V2MetricStatus(
            type="Object",
            object=k8s.V2ObjectMetricStatus(
                described_object=k8s.V2CrossVersionObjectReference(kind="Ingress", name="api"),
                metric=k8s.V2MetricIdentifier(name="hits"),
                current=k8s.V2MetricValueStatus(value="900"),
            ),
        ),
    ]
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.return_value = hpa

    result = get_autoscaler_status(clients, "demo", "web")

    assert isinstance(result, AutoscalerStatus)
    assert result.at_max_replicas is False
    assert [(m.type, m.name, m.target, m.current) for m in result.metrics] == [
        ("Pods", "requests_per_second", "100 average value", "250 average value"),
        ("Object", "hits of Ingress/web", "2k value", None),
        ("External", "queue_depth", "30 value", "12 value"),
        (
            "ContainerResource",
            "memory of container app",
            "80% average utilization",
            ("40% average utilization"),
        ),
        ("Object", "hits of Ingress/api", None, "900 value"),
    ]


def test_list_autoscalers_keeps_those_of_the_scale_target() -> None:
    clients, mocks = make_api()
    mocks.autoscaling.list_namespaced_horizontal_pod_autoscaler.return_value = (
        k8s.V2HorizontalPodAutoscalerList(
            items=[
                autoscaler("worker", target="worker", current=1),
                autoscaler("web", target="web"),
            ]
        )
    )

    every = list_autoscalers(clients, "demo")
    web = list_autoscalers(clients, "demo", scale_target="Deployment/web")

    assert isinstance(every, AutoscalerList)
    assert [a.name for a in every.autoscalers] == ["web", "worker"]
    assert isinstance(web, AutoscalerList)
    assert (web.total, web.scale_target) == (1, "Deployment/web")
    assert web.autoscalers[0].name == "web"


def test_list_autoscalers_returns_the_api_error() -> None:
    clients, mocks = make_api()
    mocks.autoscaling.list_namespaced_horizontal_pod_autoscaler.side_effect = api_error(
        403, "horizontalpodautoscalers.autoscaling is forbidden", "Forbidden"
    )

    result = list_autoscalers(clients, "demo")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.FORBIDDEN


def test_missing_autoscaler_is_not_found() -> None:
    clients, mocks = make_api()
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.side_effect = api_error(
        404, "not found", "Not Found"
    )

    result = get_autoscaler_status(clients, "demo", "web")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.NOT_FOUND
    assert "HorizontalPodAutoscaler demo/web" in result.message
