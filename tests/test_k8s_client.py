"""Tests for loading Kubernetes credentials and for API error conversion."""

from typing import Any

import pytest
from kubernetes import config
from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException

from kube_triage_agent.config import KubeConfigMode, Settings
from kube_triage_agent.k8s import KubeConfigError, load_clients
from kube_triage_agent.k8s.client import resolve_mode
from kube_triage_agent.k8s.errors import call_api, error_from_exception
from kube_triage_agent.results import ErrorKind


def settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)


def test_auto_mode_uses_in_cluster_credentials_inside_a_pod(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    assert resolve_mode(KubeConfigMode.AUTO) is KubeConfigMode.IN_CLUSTER


def test_auto_mode_uses_kubeconfig_outside_a_pod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    assert resolve_mode(KubeConfigMode.AUTO) is KubeConfigMode.KUBECONFIG


def test_explicit_mode_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KUBERNETES_SERVICE_HOST", "10.96.0.1")
    assert resolve_mode(KubeConfigMode.KUBECONFIG) is KubeConfigMode.KUBECONFIG


def test_load_clients_uses_kubeconfig_context(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(config, "load_kube_config", lambda **kwargs: calls.append(kwargs))

    clients = load_clients(
        settings(
            kube_config_mode=KubeConfigMode.KUBECONFIG,
            kube_context="kind-kube-triage",
            k8s_timeout_seconds=4,
        )
    )

    assert calls[0]["context"] == "kind-kube-triage"
    assert clients.timeout == 4
    for api in (
        clients.apps,
        clients.batch,
        clients.autoscaling,
        clients.storage,
        clients.discovery,
    ):
        assert api.api_client is clients.core.api_client
    retries = clients.core.api_client.configuration.retries
    assert retries is not None
    assert not isinstance(retries, int)
    assert retries.read == 0


def test_load_clients_uses_in_cluster_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(config, "load_incluster_config", lambda **_: calls.append("in_cluster"))
    monkeypatch.setattr(config, "load_kube_config", lambda **_: calls.append("kubeconfig"))

    load_clients(settings(kube_config_mode=KubeConfigMode.IN_CLUSTER))

    assert calls == ["in_cluster"]


def test_load_clients_raises_clear_error_without_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(**_: Any) -> None:
        raise ConfigException("Invalid kube-config file. No configuration found.")

    monkeypatch.setattr(config, "load_kube_config", fail)

    with pytest.raises(KubeConfigError, match="Could not load kubeconfig credentials"):
        load_clients(settings(kube_config_mode=KubeConfigMode.KUBECONFIG))


def test_error_from_exception_uses_reason_without_status_body() -> None:
    error = error_from_exception(
        ApiException(status=500, reason="Internal Server Error"), "Pod a/b"
    )

    assert error.error is ErrorKind.API_ERROR
    assert error.status == 500
    assert error.message == "Pod a/b: Internal Server Error"


def test_error_from_exception_keeps_non_json_body() -> None:
    exception = ApiException(status=401, reason="Unauthorized", body="token expired")

    error = error_from_exception(exception, "Pod a/b")

    assert error.error is ErrorKind.UNAUTHORIZED
    assert "token expired" in error.message


def test_call_api_converts_unexpected_exceptions() -> None:
    def broken() -> None:
        raise ValueError("unexpected response shape")

    result = call_api("Pod a/b", broken)

    assert not isinstance(result, type(None))
    assert getattr(result, "error", None) is ErrorKind.API_ERROR
    assert "ValueError" in getattr(result, "message", "")
