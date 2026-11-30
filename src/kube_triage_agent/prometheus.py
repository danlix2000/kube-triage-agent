"""Prometheus instant queries and container metric helpers."""

import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict

from kube_triage_agent.results import ErrorKind, ToolError

DEFAULT_WINDOW = timedelta(minutes=15)
# Kubernetes object names: lowercase alphanumerics, dashes, and dots.
_K8S_NAME = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    labels: dict[str, str]
    value: float | None
    timestamp: datetime


class InstantQueryResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    result_type: str
    samples: list[Sample]


class ContainerMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    container: str
    usage_bytes: float | None = None
    peak_bytes: float | None = None
    limit_bytes: float | None = None
    peak_to_limit_ratio: float | None = None


class ContainerMemoryReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    namespace: str
    pod: str
    window: str
    containers: list[ContainerMemory]


class ContainerRestarts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    container: str
    total_restarts: float | None = None
    restarts_in_window: float | None = None
    restarts_per_hour: float | None = None


class ContainerRestartReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    namespace: str
    pod: str
    window: str
    containers: list[ContainerRestarts]


def promql_duration(window: timedelta) -> str:
    return f"{max(int(window.total_seconds()), 1)}s"


def promql_timeout(seconds: float) -> str:
    """Format a timeout for the Prometheus API, which rejects fractional durations."""
    return f"{max(int(seconds * 1000), 1)}ms"


def label_value(value: str) -> str:
    """Escape a string for use inside a double quoted PromQL label matcher."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _invalid_name(kind: str, value: str) -> ToolError | None:
    if _K8S_NAME.fullmatch(value):
        return None
    return ToolError(
        error=ErrorKind.INVALID_REQUEST, message=f"{value!r} is not a valid {kind} name."
    )


class PrometheusClient:
    """A small client for the Prometheus HTTP API with a timeout on every request."""

    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 10.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.timeout = timeout
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
        )

    def close(self) -> None:
        self._http.close()

    def query(self, promql: str, *, timeout: float | None = None) -> InstantQueryResult | ToolError:
        """Run an instant query and return its samples, or a ToolError."""
        timeout = timeout or self.timeout
        try:
            response = self._http.get(
                "/api/v1/query",
                params={"query": promql, "timeout": promql_timeout(timeout)},
                timeout=timeout,
            )
        except httpx.TimeoutException:
            return ToolError(
                error=ErrorKind.TIMEOUT, message=f"Prometheus did not answer within {timeout}s."
            )
        except httpx.HTTPError as error:
            return ToolError(
                error=ErrorKind.UNAVAILABLE, message=f"Prometheus is unreachable: {error}"
            )
        return _parse_response(promql, response)

    def container_memory(
        self, namespace: str, pod: str, *, window: timedelta = DEFAULT_WINDOW
    ) -> ContainerMemoryReport | ToolError:
        """Compare the current and peak working set memory of each container to its limit."""
        invalid = _invalid_name("namespace", namespace) or _invalid_name("pod", pod)
        if invalid:
            return invalid
        selector = f'namespace="{label_value(namespace)}", pod="{label_value(pod)}"'
        usage_selector = f'{selector}, container!="", container!="POD"'
        duration = promql_duration(window)
        results = {
            "usage": self.query(
                f"max by (container) (container_memory_working_set_bytes{{{usage_selector}}})"
            ),
            "peak": self.query(
                "max by (container) (max_over_time("
                f"container_memory_working_set_bytes{{{usage_selector}}}[{duration}]))"
            ),
            "limit": self.query(
                "max by (container) (kube_pod_container_resource_limits"
                f'{{{selector}, resource="memory"}})'
            ),
        }
        values = _by_container(results)
        if isinstance(values, ToolError):
            return values
        containers = []
        for name in sorted(values):
            usage, peak, limit = (values[name].get(k) for k in ("usage", "peak", "limit"))
            ratio = round(peak / limit, 3) if peak is not None and limit else None
            containers.append(
                ContainerMemory(
                    container=name,
                    usage_bytes=usage,
                    peak_bytes=peak,
                    limit_bytes=limit,
                    peak_to_limit_ratio=ratio,
                )
            )
        return ContainerMemoryReport(
            namespace=namespace, pod=pod, window=duration, containers=containers
        )

    def container_restarts(
        self, namespace: str, pod: str, *, window: timedelta = DEFAULT_WINDOW
    ) -> ContainerRestartReport | ToolError:
        """Return the total restarts and the restart rate of each container in the window."""
        invalid = _invalid_name("namespace", namespace) or _invalid_name("pod", pod)
        if invalid:
            return invalid
        selector = f'namespace="{label_value(namespace)}", pod="{label_value(pod)}"'
        duration = promql_duration(window)
        results = {
            "total": self.query(
                f"max by (container) (kube_pod_container_status_restarts_total{{{selector}}})"
            ),
            "window": self.query(
                "max by (container) (increase("
                f"kube_pod_container_status_restarts_total{{{selector}}}[{duration}]))"
            ),
        }
        values = _by_container(results)
        if isinstance(values, ToolError):
            return values
        hours = window.total_seconds() / 3600
        containers = []
        for name in sorted(values):
            in_window = values[name].get("window")
            containers.append(
                ContainerRestarts(
                    container=name,
                    total_restarts=values[name].get("total"),
                    restarts_in_window=round(in_window, 2) if in_window is not None else None,
                    restarts_per_hour=(
                        round(in_window / hours, 2) if in_window is not None and hours else None
                    ),
                )
            )
        return ContainerRestartReport(
            namespace=namespace, pod=pod, window=duration, containers=containers
        )


def _by_container(
    results: dict[str, InstantQueryResult | ToolError],
) -> dict[str, dict[str, float]] | ToolError:
    """Merge several per container query results into one mapping per container."""
    merged: dict[str, dict[str, float]] = {}
    for key, result in results.items():
        if isinstance(result, ToolError):
            return result
        for sample in result.samples:
            container = sample.labels.get("container")
            if container and sample.value is not None:
                merged.setdefault(container, {})[key] = sample.value
    return merged


def _number(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _parse_response(promql: str, response: httpx.Response) -> InstantQueryResult | ToolError:
    try:
        body = response.json()
    except ValueError:
        return ToolError(
            error=ErrorKind.API_ERROR,
            status=response.status_code,
            message=f"Prometheus returned a non-JSON response with HTTP {response.status_code}.",
        )
    if not isinstance(body, dict):
        return ToolError(error=ErrorKind.API_ERROR, message="Prometheus returned an invalid body.")
    if body.get("status") != "success":
        kind = ErrorKind.INVALID_REQUEST if response.status_code == 400 else ErrorKind.API_ERROR
        return ToolError(
            error=kind,
            status=response.status_code,
            message=f"Prometheus query failed: {body.get('errorType')}: {body.get('error')}",
        )

    data = body.get("data") or {}
    result_type = str(data.get("resultType", ""))
    try:
        samples = _samples(result_type, data.get("result"))
    except (KeyError, TypeError, ValueError, OverflowError):
        samples = None
    if samples is None:
        return ToolError(
            error=ErrorKind.API_ERROR,
            message=f"Prometheus returned an unexpected {result_type or 'empty'} result.",
        )
    return InstantQueryResult(query=promql, result_type=result_type, samples=samples)


def _sample(labels: dict[str, str], point: Any) -> Sample:
    timestamp, value = point
    return Sample(
        labels=labels,
        value=_number(value),
        timestamp=datetime.fromtimestamp(float(timestamp), UTC),
    )


def _samples(result_type: str, raw: Any) -> list[Sample] | None:
    """Convert the result of an instant query, or return None for an unsupported shape."""
    if result_type == "vector" and isinstance(raw, list):
        return [
            _sample({str(k): str(v) for k, v in item.get("metric", {}).items()}, item["value"])
            for item in raw
        ]
    if result_type == "scalar" and isinstance(raw, list):
        return [_sample({}, raw)]
    return None
