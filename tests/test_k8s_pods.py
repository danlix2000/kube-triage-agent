"""Tests for the pod status and log tools with mocked Kubernetes API responses."""

import pytest
from kubernetes import client as k8s
from urllib3.exceptions import MaxRetryError, NewConnectionError, ReadTimeoutError

from kube_triage_agent.k8s import get_pod_logs, get_pod_status
from kube_triage_agent.k8s.models import PodLogs, PodStatus
from kube_triage_agent.k8s.pods import MAX_TAIL_LINES
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import api_error, crashloop_pod, make_clients, oomkilled_pod


def test_get_pod_status_summarizes_crash_looping_container() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod.return_value = crashloop_pod()

    status = get_pod_status(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert isinstance(status, PodStatus)
    assert status.phase == "Running"
    assert status.node_name == "kube-triage-worker"
    ready = next(c for c in status.conditions if c.type == "Ready")
    assert ready.status == "False"
    assert ready.reason == "ContainersNotReady"
    container = status.containers[0]
    assert container.name == "payments-api"
    assert container.ready is False
    assert container.restart_count == 5
    assert container.state.state == "waiting"
    assert container.state.reason == "CrashLoopBackOff"
    assert container.last_termination is not None
    assert container.last_termination.reason == "Error"
    assert container.last_termination.exit_code == 1


def test_get_pod_status_reports_oom_termination_and_limits() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod.return_value = oomkilled_pod()

    status = get_pod_status(clients, "demo", "report-generator-86f4766f68-7ps7v")

    assert isinstance(status, PodStatus)
    container = status.containers[0]
    assert container.last_termination is not None
    assert container.last_termination.reason == "OOMKilled"
    assert container.last_termination.exit_code == 137
    assert container.spec is not None
    assert container.spec.limits == {"memory": "16Mi"}
    assert container.spec.requests == {"cpu": "5m", "memory": "8Mi"}


def test_container_spec_lists_env_names_and_sources_without_values() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod.return_value = crashloop_pod()

    status = get_pod_status(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert isinstance(status, PodStatus)
    spec = status.containers[0].spec
    assert spec is not None
    assert [(e.name, e.source, e.ref) for e in spec.env] == [
        ("LOG_LEVEL", "value", None),
        ("API_TOKEN", "value", None),
        ("DB_PASSWORD", "secretKeyRef", "db-credentials/password"),
    ]
    assert [(e.kind, e.name) for e in spec.env_from] == [("configMap", "payments-config")]
    assert "supersecretvalue" not in status.model_dump_json()
    assert spec.readiness_probe is not None
    assert spec.readiness_probe.type == "http"
    assert spec.readiness_probe.port == 80
    assert spec.readiness_probe.path == "/healthz"
    assert [p.container_port for p in spec.ports] == [8080]


@pytest.mark.parametrize(
    ("probe", "expected"),
    [
        (
            k8s.V1Probe(tcp_socket=k8s.V1TCPSocketAction(port=5432)),
            {"type": "tcp", "port": 5432},
        ),
        (
            # The API JSON key is "exec". The client stores it in the var_exec field.
            k8s.V1Probe.model_validate({"exec": {"command": ["cat", "/tmp/ready"]}}),
            {"type": "exec", "command": ["cat", "/tmp/ready"]},
        ),
        (k8s.V1Probe(grpc=k8s.V1GRPCAction(port=9000)), {"type": "grpc", "port": 9000}),
        (
            k8s.V1Probe(http_get=k8s.V1HTTPGetAction(port="http", path="/ready")),
            {"type": "http", "port": "http", "path": "/ready"},
        ),
    ],
)
def test_probe_summary_by_type(probe: k8s.V1Probe, expected: dict[str, object]) -> None:
    clients, core, _ = make_clients()
    pod = crashloop_pod()
    assert pod.spec is not None
    pod.spec.containers[0].liveness_probe = probe
    core.read_namespaced_pod.return_value = pod

    status = get_pod_status(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert isinstance(status, PodStatus)
    spec = status.containers[0].spec
    assert spec is not None
    assert spec.liveness_probe is not None
    assert spec.liveness_probe.model_dump(exclude_none=True) == expected


def test_get_pod_status_handles_pending_pod_without_container_status() -> None:
    clients, core, _ = make_clients()
    pod = crashloop_pod()
    assert pod.status is not None
    pod.status.phase = "Pending"
    pod.status.container_statuses = None
    core.read_namespaced_pod.return_value = pod

    status = get_pod_status(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert isinstance(status, PodStatus)
    assert status.phase == "Pending"
    assert status.containers[0].state.state == "unknown"
    assert status.containers[0].restart_count == 0


def test_get_pod_status_includes_init_containers() -> None:
    clients, core, _ = make_clients()
    pod = crashloop_pod()
    assert pod.spec is not None
    assert pod.status is not None
    pod.spec.init_containers = [k8s.V1Container(name="migrate", image="busybox:1.38.0")]
    pod.status.init_container_statuses = [
        k8s.V1ContainerStatus(
            name="migrate",
            image="busybox:1.38.0",
            image_id="",
            ready=False,
            restart_count=2,
            state=k8s.V1ContainerState(
                terminated=k8s.V1ContainerStateTerminated(reason="Error", exit_code=2)
            ),
        )
    ]
    core.read_namespaced_pod.return_value = pod

    status = get_pod_status(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert isinstance(status, PodStatus)
    init = status.containers[0]
    assert init.name == "migrate"
    assert init.init_container is True
    assert init.state.state == "terminated"
    assert init.state.exit_code == 2


def test_get_pod_status_uses_client_timeout_unless_overridden() -> None:
    clients, core, _ = make_clients(timeout=7.0)
    core.read_namespaced_pod.return_value = crashloop_pod()

    get_pod_status(clients, "demo", "web")
    get_pod_status(clients, "demo", "web", timeout=2.5)

    calls = core.read_namespaced_pod.call_args_list
    assert calls[0].args == ("web", "demo")
    assert calls[0].kwargs == {"_request_timeout": 7.0}
    assert calls[1].kwargs == {"_request_timeout": 2.5}


def test_get_pod_status_returns_not_found_error_for_deleted_pod() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod.side_effect = api_error(404, 'pods "web-1" not found', "Not Found")

    status = get_pod_status(clients, "demo", "web-1")

    assert isinstance(status, ToolError)
    assert status.error is ErrorKind.NOT_FOUND
    assert status.status == 404
    assert "Pod demo/web-1 was not found" in status.message
    assert 'pods "web-1" not found' in status.message


def test_get_pod_status_returns_forbidden_error() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod.side_effect = api_error(
        403, 'pods "web-1" is forbidden: User cannot get resource "pods"', "Forbidden"
    )

    status = get_pod_status(clients, "demo", "web-1")

    assert isinstance(status, ToolError)
    assert status.error is ErrorKind.FORBIDDEN
    assert "forbidden" in status.message


def test_get_pod_status_returns_timeout_error() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod.side_effect = ReadTimeoutError(None, "/api", "Read timed out.")  # type: ignore[arg-type]

    status = get_pod_status(clients, "demo", "web-1")

    assert isinstance(status, ToolError)
    assert status.error is ErrorKind.TIMEOUT


def test_get_pod_status_returns_unavailable_error_when_api_is_unreachable() -> None:
    clients, core, _ = make_clients()
    reason = NewConnectionError(None, "Connection refused")  # type: ignore[arg-type]
    core.read_namespaced_pod.side_effect = MaxRetryError(None, "/api", reason)  # type: ignore[arg-type]

    status = get_pod_status(clients, "demo", "web-1")

    assert isinstance(status, ToolError)
    assert status.error is ErrorKind.UNAVAILABLE


def test_get_pod_logs_passes_request_options() -> None:
    clients, core, _ = make_clients(timeout=7.0)
    core.read_namespaced_pod_log.return_value = "line 1\nline 2\n"

    logs = get_pod_logs(
        clients, "demo", "web-1", container="app", tail_lines=50, previous=True, timeout=3
    )

    assert isinstance(logs, PodLogs)
    assert logs.text == "line 1\nline 2\n"
    assert logs.line_count == 2
    assert logs.truncated is False
    assert logs.previous is True
    kwargs = core.read_namespaced_pod_log.call_args.kwargs
    assert kwargs["container"] == "app"
    assert kwargs["tail_lines"] == 50
    assert kwargs["previous"] is True
    assert kwargs["_request_timeout"] == 3
    assert kwargs["limit_bytes"] > 0


def test_get_pod_logs_defaults_to_100_lines() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod_log.return_value = ""

    logs = get_pod_logs(clients, "demo", "web-1")

    assert isinstance(logs, PodLogs)
    assert core.read_namespaced_pod_log.call_args.kwargs["tail_lines"] == 100
    assert core.read_namespaced_pod_log.call_args.kwargs["previous"] is False
    assert logs.line_count == 0


@pytest.mark.parametrize(("requested", "sent"), [(0, 1), (-5, 1), (10**6, MAX_TAIL_LINES)])
def test_get_pod_logs_clamps_tail_lines(requested: int, sent: int) -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod_log.return_value = ""

    get_pod_logs(clients, "demo", "web-1", tail_lines=requested)

    assert core.read_namespaced_pod_log.call_args.kwargs["tail_lines"] == sent


def test_get_pod_logs_truncates_long_logs_and_keeps_latest_lines() -> None:
    clients, core, _ = make_clients()
    lines = [f"request {i} handled" for i in range(500)]
    lines.append("fatal: required environment variable DATABASE_URL is not set")
    core.read_namespaced_pod_log.return_value = "\n".join(lines)

    logs = get_pod_logs(clients, "demo", "web-1", max_chars=600)

    assert isinstance(logs, PodLogs)
    assert logs.truncated is True
    assert len(logs.text) <= 600
    assert logs.text.endswith("DATABASE_URL is not set")
    assert logs.text.startswith("[truncated ")
    assert "request 0 handled" not in logs.text


def test_get_pod_logs_reports_missing_previous_instance() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod_log.side_effect = api_error(
        400, 'previous terminated container "app" in pod "web-1" not found', "Bad Request"
    )

    logs = get_pod_logs(clients, "demo", "web-1", container="app", previous=True)

    assert isinstance(logs, ToolError)
    assert logs.error is ErrorKind.INVALID_REQUEST
    assert "previous log" in logs.message
    assert "not found" in logs.message


def test_get_pod_logs_reports_logs_removed_by_the_kubelet() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod_log.return_value = (
        "unable to retrieve container logs for containerd://c6c3ab451cc74d68"
    )

    logs = get_pod_logs(clients, "demo", "web-1", container="app", previous=True)

    assert isinstance(logs, ToolError)
    assert logs.error is ErrorKind.NOT_FOUND
    assert "previous log is no longer available on the node" in logs.message


def test_get_pod_status_lists_labels_and_volume_claims() -> None:
    clients, core, _ = make_clients()
    pod = crashloop_pod("db-0")
    assert pod.spec is not None
    pod.spec.volumes = [
        k8s.V1Volume(
            name="data",
            persistent_volume_claim=k8s.V1PersistentVolumeClaimVolumeSource(claim_name="data-db-0"),
        ),
        k8s.V1Volume(
            name="scratch",
            ephemeral=k8s.V1EphemeralVolumeSource(
                volume_claim_template=k8s.V1PersistentVolumeClaimTemplate(
                    spec=k8s.V1PersistentVolumeClaimSpec(access_modes=["ReadWriteOnce"])
                )
            ),
        ),
        k8s.V1Volume(name="config", config_map=k8s.V1ConfigMapVolumeSource(name="db-config")),
    ]
    core.read_namespaced_pod.return_value = pod

    status = get_pod_status(clients, "demo", "db-0")

    assert isinstance(status, PodStatus)
    assert status.labels == {
        "app.kubernetes.io/name": "payments-api",
        "pod-template-hash": "7fd767d755",
    }
    assert status.persistent_volume_claims == ["data-db-0", "db-0-scratch"]
