"""Tests for the Prometheus client with a mocked HTTP transport."""

from collections.abc import Callable
from datetime import timedelta

import httpx
import pytest

from kube_triage_agent.prometheus import (
    ContainerMemoryReport,
    ContainerRestartReport,
    InstantQueryResult,
    PrometheusClient,
    label_value,
)
from kube_triage_agent.results import ErrorKind, ToolError

Handler = Callable[[httpx.Request], httpx.Response]


def vector(*samples: tuple[dict[str, str], str]) -> dict[str, object]:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [
                {"metric": labels, "value": [1764504000.0, value]} for labels, value in samples
            ],
        },
    }


def client_with(handler: Handler, timeout: float = 5.0) -> PrometheusClient:
    return PrometheusClient(
        "http://prometheus:9090/", timeout=timeout, transport=httpx.MockTransport(handler)
    )


def test_query_parses_vector_samples_and_sends_timeouts() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=vector(({"container": "app"}, "123.5")))

    result = client_with(handler, timeout=4.5).query("up")

    assert isinstance(result, InstantQueryResult)
    assert result.result_type == "vector"
    assert result.samples[0].labels == {"container": "app"}
    assert result.samples[0].value == 123.5
    assert result.samples[0].timestamp.year == 2025
    request = requests[0]
    assert request.url.path == "/api/v1/query"
    assert request.url.params["query"] == "up"
    assert request.url.params["timeout"] == "4500ms"
    assert request.extensions["timeout"]["read"] == 4.5


def test_query_parses_scalar_result() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"status": "success", "data": {"resultType": "scalar", "result": [1.0, "42"]}},
        )

    result = client_with(handler).query("scalar(42)")

    assert isinstance(result, InstantQueryResult)
    assert result.samples[0].value == 42


def test_query_maps_non_finite_values_to_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=vector(({}, "NaN"), ({}, "+Inf")))

    result = client_with(handler).query("x")

    assert isinstance(result, InstantQueryResult)
    assert [sample.value for sample in result.samples] == [None, None]


def test_query_reports_bad_query_as_invalid_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={"status": "error", "errorType": "bad_data", "error": "parse error at char 5"},
        )

    result = client_with(handler).query("rate(")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.INVALID_REQUEST
    assert result.status == 400
    assert "bad_data: parse error at char 5" in result.message


def test_query_reports_non_json_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>Bad Gateway</html>")

    result = client_with(handler).query("up")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.API_ERROR
    assert result.status == 502


def test_query_reports_unexpected_result_shape() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"status": "success", "data": {"resultType": "vector", "result": [{}]}}
        )

    result = client_with(handler).query("up")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.API_ERROR


def test_query_reports_timeout() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    result = client_with(handler, timeout=2).query("up")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.TIMEOUT
    assert "2" in result.message


def test_query_reports_unreachable_server() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    result = client_with(handler).query("up")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.UNAVAILABLE


def test_container_memory_compares_usage_and_peak_with_limit() -> None:
    queries: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        query = request.url.params["query"]
        queries.append(query)
        if "max_over_time" in query:
            return httpx.Response(200, json=vector(({"container": "app"}, "25165824")))
        if "resource_limits" in query:
            return httpx.Response(200, json=vector(({"container": "app"}, "25165824")))
        return httpx.Response(200, json=vector(({"container": "app"}, "1048576")))

    result = client_with(handler).container_memory(
        "demo", "report-generator-abc", window=timedelta(minutes=10)
    )

    assert isinstance(result, ContainerMemoryReport)
    assert result.window == "600s"
    memory = result.containers[0]
    assert memory.container == "app"
    assert memory.usage_bytes == 1048576
    assert memory.peak_bytes == 25165824
    assert memory.limit_bytes == 25165824
    assert memory.peak_to_limit_ratio == 1.0
    assert all('namespace="demo", pod="report-generator-abc"' in query for query in queries)
    assert any("[600s]" in query for query in queries)


def test_container_memory_without_limit_has_no_ratio() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "resource_limits" in request.url.params["query"]:
            return httpx.Response(200, json=vector())
        return httpx.Response(200, json=vector(({"container": "app"}, "1000")))

    result = client_with(handler).container_memory("demo", "web")

    assert isinstance(result, ContainerMemoryReport)
    assert result.containers[0].limit_bytes is None
    assert result.containers[0].peak_to_limit_ratio is None


def test_container_restarts_reports_rate_per_hour() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "increase" in request.url.params["query"]:
            return httpx.Response(200, json=vector(({"container": "app"}, "4.4")))
        return httpx.Response(200, json=vector(({"container": "app"}, "6")))

    result = client_with(handler).container_restarts(
        "demo", "payments-api-abc", window=timedelta(minutes=15)
    )

    assert isinstance(result, ContainerRestartReport)
    restarts = result.containers[0]
    assert restarts.total_restarts == 6
    assert restarts.restarts_in_window == 4.4
    assert restarts.restarts_per_hour == 17.6


def test_helper_returns_the_first_query_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503, json={"status": "error", "errorType": "unavailable", "error": "busy"}
        )

    result = client_with(handler).container_restarts("demo", "web")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.API_ERROR


@pytest.mark.parametrize(
    ("namespace", "pod"),
    [("demo", 'web"} or vector(1) #'), ("Demo", "web"), ("demo", ""), ("demo", "web\n")],
)
def test_helpers_reject_invalid_names_without_querying(namespace: str, pod: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    client = client_with(handler)

    for result in (
        client.container_memory(namespace, pod),
        client.container_restarts(namespace, pod),
    ):
        assert isinstance(result, ToolError)
        assert result.error is ErrorKind.INVALID_REQUEST


def test_label_value_escapes_quotes_backslashes_and_newlines() -> None:
    assert label_value('a"b\\c\nd') == 'a\\"b\\\\c\\nd'
