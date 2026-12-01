"""Construction of Kubernetes API clients from in-cluster or kubeconfig credentials."""

import os
from dataclasses import dataclass

from kubernetes import client, config
from kubernetes.config.config_exception import ConfigException
from urllib3.util.retry import Retry

from kube_triage_agent.config import KubeConfigMode, Settings

IN_CLUSTER_ENV_VAR = "KUBERNETES_SERVICE_HOST"


class KubeConfigError(RuntimeError):
    """Kubernetes credentials could not be loaded."""


@dataclass(frozen=True)
class K8sClients:
    """API clients and the default request timeout in seconds for every call."""

    core: client.CoreV1Api
    apps: client.AppsV1Api
    batch: client.BatchV1Api
    autoscaling: client.AutoscalingV2Api
    storage: client.StorageV1Api
    discovery: client.DiscoveryV1Api
    timeout: float = 10.0


def resolve_mode(mode: KubeConfigMode) -> KubeConfigMode:
    """Pick in-cluster credentials when running in a pod and kubeconfig otherwise."""
    if mode is not KubeConfigMode.AUTO:
        return mode
    if os.environ.get(IN_CLUSTER_ENV_VAR):
        return KubeConfigMode.IN_CLUSTER
    return KubeConfigMode.KUBECONFIG


def load_clients(settings: Settings) -> K8sClients:
    """Load credentials as configured and return a client for each API the tools read."""
    configuration = client.Configuration()
    mode = resolve_mode(settings.kube_config_mode)
    try:
        if mode is KubeConfigMode.IN_CLUSTER:
            config.load_incluster_config(client_configuration=configuration)
        else:
            config.load_kube_config(
                context=settings.kube_context, client_configuration=configuration
            )
    except (ConfigException, OSError) as error:
        raise KubeConfigError(f"Could not load {mode.value} credentials: {error}") from error

    # Retry a failed connection once, but never repeat a request that timed out, so the
    # configured timeout bounds every call.
    configuration.retries = Retry(total=1, connect=1, read=0, status=0, other=0)
    api_client = client.ApiClient(configuration)
    return K8sClients(
        core=client.CoreV1Api(api_client),
        apps=client.AppsV1Api(api_client),
        batch=client.BatchV1Api(api_client),
        autoscaling=client.AutoscalingV2Api(api_client),
        storage=client.StorageV1Api(api_client),
        discovery=client.DiscoveryV1Api(api_client),
        timeout=settings.k8s_timeout_seconds,
    )
