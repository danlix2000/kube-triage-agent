"""Pod status and log tools."""

from kubernetes.client import (
    V1Container,
    V1ContainerState,
    V1ContainerStatus,
    V1Pod,
    V1Probe,
    V1ResourceRequirements,
)

from kube_triage_agent.config import DEFAULT_MAX_TOOL_OUTPUT_CHARS
from kube_triage_agent.k8s.client import K8sClients
from kube_triage_agent.k8s.errors import call_api, guarded
from kube_triage_agent.k8s.models import (
    ContainerInfo,
    ContainerPort,
    ContainerSpec,
    ContainerState,
    EnvFrom,
    EnvVar,
    PodLogs,
    PodStatus,
    Probe,
    conditions_from,
)
from kube_triage_agent.results import ErrorKind, ToolError
from kube_triage_agent.tool_output import truncate_text

DEFAULT_TAIL_LINES = 100
MAX_TAIL_LINES = 5000
# Upper bound on the log bytes fetched from the API, independent of the output limit.
MAX_LOG_BYTES = 512 * 1024
_UNAVAILABLE_LOG_PREFIX = "unable to retrieve container logs for "


def read_pod(
    clients: K8sClients, namespace: str, name: str, timeout: float | None = None
) -> V1Pod | ToolError:
    """Read a pod object, or return a ToolError."""
    return call_api(
        f"Pod {namespace}/{name}",
        lambda: clients.core.read_namespaced_pod(
            name, namespace, _request_timeout=timeout or clients.timeout
        ),
    )


@guarded
def get_pod_status(
    clients: K8sClients, namespace: str, name: str, *, timeout: float | None = None
) -> PodStatus | ToolError:
    """Return the phase, conditions, and container states of a pod."""
    pod = read_pod(clients, namespace, name, timeout)
    if isinstance(pod, ToolError):
        return pod
    return pod_status_from(pod)


def pod_status_from(pod: V1Pod) -> PodStatus:
    metadata = pod.metadata
    spec = pod.spec
    status = pod.status
    statuses = {s.name: s for s in (status.container_statuses or [])} if status else {}
    init_statuses = {s.name: s for s in (status.init_container_statuses or [])} if status else {}

    containers: list[ContainerInfo] = []
    if spec is not None:
        for container in spec.init_containers or []:
            containers.append(_container_info(container, init_statuses.get(container.name), True))
        for container in spec.containers:
            containers.append(_container_info(container, statuses.get(container.name), False))

    name = (metadata.name if metadata else None) or ""
    return PodStatus(
        namespace=(metadata.namespace if metadata else None) or "",
        name=name,
        labels=dict((metadata.labels if metadata else None) or {}),
        phase=status.phase if status else None,
        reason=status.reason if status else None,
        message=status.message if status else None,
        node_name=spec.node_name if spec else None,
        qos_class=status.qos_class if status else None,
        created_at=metadata.creation_timestamp if metadata else None,
        start_time=status.start_time if status else None,
        deletion_requested_at=metadata.deletion_timestamp if metadata else None,
        persistent_volume_claims=_claim_names(pod, name),
        conditions=conditions_from(status.conditions if status else None),
        containers=containers,
    )


def _claim_names(pod: V1Pod, name: str) -> list[str]:
    """Return the PersistentVolumeClaims that the volumes of a pod use.

    A generic ephemeral volume gets a claim named after the pod and the volume.
    """
    claims: list[str] = []
    for volume in (pod.spec.volumes if pod.spec else None) or []:
        if volume.persistent_volume_claim is not None:
            claims.append(volume.persistent_volume_claim.claim_name)
        elif volume.ephemeral is not None:
            claims.append(f"{name}-{volume.name}")
    return claims


def _container_info(
    container: V1Container, status: V1ContainerStatus | None, init_container: bool
) -> ContainerInfo:
    if status is None:
        return ContainerInfo(
            name=container.name,
            init_container=init_container,
            image=container.image,
            state=ContainerState(state="unknown", reason="NoStatusReported"),
            spec=_container_spec(container),
        )
    last = status.last_state.terminated if status.last_state else None
    return ContainerInfo(
        name=container.name,
        init_container=init_container,
        image=status.image or container.image,
        ready=status.ready,
        started=status.started,
        restart_count=status.restart_count,
        state=_state(status.state),
        last_termination=_state(V1ContainerState(terminated=last)) if last else None,
        spec=_container_spec(container),
    )


def _state(state: V1ContainerState | None) -> ContainerState:
    if state is None:
        return ContainerState(state="unknown")
    if state.terminated is not None:
        terminated = state.terminated
        return ContainerState(
            state="terminated",
            reason=terminated.reason,
            message=terminated.message,
            exit_code=terminated.exit_code,
            signal=terminated.signal,
            started_at=terminated.started_at,
            finished_at=terminated.finished_at,
        )
    if state.waiting is not None:
        return ContainerState(
            state="waiting", reason=state.waiting.reason, message=state.waiting.message
        )
    if state.running is not None:
        return ContainerState(state="running", started_at=state.running.started_at)
    return ContainerState(state="unknown")


def _quantities(values: dict[str, str] | None) -> dict[str, str]:
    return {key: str(value) for key, value in (values or {}).items()}


def _container_spec(container: V1Container) -> ContainerSpec:
    resources = container.resources or V1ResourceRequirements()
    env: list[EnvVar] = []
    for variable in container.env or []:
        source = variable.value_from
        if source is None:
            env.append(EnvVar(name=variable.name, source="value"))
        elif source.config_map_key_ref is not None:
            config_map = source.config_map_key_ref
            env.append(
                EnvVar(
                    name=variable.name,
                    source="configMapKeyRef",
                    ref=f"{config_map.name}/{config_map.key}",
                )
            )
        elif source.secret_key_ref is not None:
            # Only the Secret name and key are recorded. The Secret itself is never read.
            secret = source.secret_key_ref
            env.append(
                EnvVar(name=variable.name, source="secretKeyRef", ref=f"{secret.name}/{secret.key}")
            )
        elif source.field_ref is not None:
            env.append(
                EnvVar(name=variable.name, source="fieldRef", ref=source.field_ref.field_path)
            )
        elif source.resource_field_ref is not None:
            env.append(
                EnvVar(
                    name=variable.name,
                    source="resourceFieldRef",
                    ref=source.resource_field_ref.resource,
                )
            )

    env_from: list[EnvFrom] = []
    for item in container.env_from or []:
        if item.config_map_ref is not None and item.config_map_ref.name:
            env_from.append(
                EnvFrom(
                    kind="configMap",
                    name=item.config_map_ref.name,
                    optional=item.config_map_ref.optional,
                )
            )
        if item.secret_ref is not None and item.secret_ref.name:
            env_from.append(
                EnvFrom(kind="secret", name=item.secret_ref.name, optional=item.secret_ref.optional)
            )

    return ContainerSpec(
        ports=[
            ContainerPort(name=p.name, container_port=p.container_port, protocol=p.protocol)
            for p in container.ports or []
        ],
        requests=_quantities(resources.requests),
        limits=_quantities(resources.limits),
        readiness_probe=_probe(container.readiness_probe),
        liveness_probe=_probe(container.liveness_probe),
        startup_probe=_probe(container.startup_probe),
        env=env,
        env_from=env_from,
    )


def _probe(probe: V1Probe | None) -> Probe | None:
    if probe is None:
        return None
    summary = Probe(
        type="unknown",
        initial_delay_seconds=probe.initial_delay_seconds,
        period_seconds=probe.period_seconds,
        failure_threshold=probe.failure_threshold,
    )
    if probe.http_get is not None:
        return summary.model_copy(
            update={"type": "http", "port": probe.http_get.port, "path": probe.http_get.path}
        )
    if probe.tcp_socket is not None:
        return summary.model_copy(update={"type": "tcp", "port": probe.tcp_socket.port})
    if probe.var_exec is not None:
        return summary.model_copy(update={"type": "exec", "command": probe.var_exec.command})
    if probe.grpc is not None:
        return summary.model_copy(update={"type": "grpc", "port": probe.grpc.port})
    return summary


@guarded
def get_pod_logs(
    clients: K8sClients,
    namespace: str,
    name: str,
    *,
    container: str | None = None,
    tail_lines: int = DEFAULT_TAIL_LINES,
    previous: bool = False,
    max_chars: int = DEFAULT_MAX_TOOL_OUTPUT_CHARS,
    timeout: float | None = None,
) -> PodLogs | ToolError:
    """Return the last tail_lines lines of a container log.

    With previous=True the log of the previous, terminated instance of the container is
    returned, which holds the output of a crashed container after a restart. Long logs are
    cut to max_chars characters, keeping the most recent lines.
    """
    tail_lines = max(1, min(tail_lines, MAX_TAIL_LINES))
    instance = "previous log" if previous else "log"
    target = f"container {container}" if container else "default container"
    text = call_api(
        f"Pod {namespace}/{name} {target} {instance}",
        lambda: clients.core.read_namespaced_pod_log(
            name,
            namespace,
            container=container,
            tail_lines=tail_lines,
            previous=previous,
            limit_bytes=MAX_LOG_BYTES,
            _request_timeout=timeout or clients.timeout,
        ),
    )
    if isinstance(text, ToolError):
        return text
    if text.startswith(_UNAVAILABLE_LOG_PREFIX):
        # The kubelet answers with this placeholder instead of an error once the log file
        # of a removed container instance is gone.
        return ToolError(
            error=ErrorKind.NOT_FOUND,
            message=(
                f"Pod {namespace}/{name} {target} {instance} is no longer available on the "
                f"node. ({text.strip()})"
            ),
        )

    shortened = truncate_text(text, max_chars, keep="tail")
    return PodLogs(
        namespace=namespace,
        pod=name,
        container=container,
        previous=previous,
        tail_lines=tail_lines,
        line_count=len(text.splitlines()),
        truncated=shortened != text,
        text=shortened,
    )
