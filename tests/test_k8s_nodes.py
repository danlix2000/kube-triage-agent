"""Tests for the node condition tool."""

from kubernetes import client as k8s

from kube_triage_agent.k8s import get_node_conditions
from kube_triage_agent.k8s.models import NodeConditions
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import api_error, make_clients


def node(conditions: dict[str, str], *, unschedulable: bool = False) -> k8s.V1Node:
    return k8s.V1Node(
        metadata=k8s.V1ObjectMeta(name="kube-triage-worker"),
        spec=k8s.V1NodeSpec(
            unschedulable=unschedulable,
            taints=[
                k8s.V1Taint(key="node.kubernetes.io/memory-pressure", effect="NoSchedule"),
                k8s.V1Taint(key="dedicated", value="gpu", effect="NoExecute"),
            ],
        ),
        status=k8s.V1NodeStatus(
            allocatable={"cpu": "8", "memory": "32Gi", "hugepages-2Mi": "0", "pods": "110"},
            conditions=[
                k8s.V1NodeCondition(type=kind, status=value, reason=f"Kubelet{kind}")
                for kind, value in conditions.items()
            ],
            node_info=k8s.V1NodeSystemInfo(
                architecture="amd64",
                boot_id="",
                container_runtime_version="containerd://2.1.0",
                kernel_version="6.8.0",
                kube_proxy_version="",
                kubelet_version="v1.37.0",
                machine_id="",
                operating_system="linux",
                os_image="Debian",
                system_uuid="",
            ),
        ),
    )


def test_get_node_conditions_reports_pressure_flags_and_taints() -> None:
    clients, core, _ = make_clients()
    core.read_node.return_value = node(
        {
            "Ready": "True",
            "MemoryPressure": "True",
            "DiskPressure": "False",
            "PIDPressure": "False",
        },
        unschedulable=True,
    )

    result = get_node_conditions(clients, "kube-triage-worker")

    assert isinstance(result, NodeConditions)
    assert result.ready is True
    assert result.memory_pressure is True
    assert result.disk_pressure is False
    assert result.pid_pressure is False
    assert result.network_unavailable is False
    assert result.unschedulable is True
    assert result.taints == [
        "node.kubernetes.io/memory-pressure:NoSchedule",
        "dedicated=gpu:NoExecute",
    ]
    assert result.allocatable == {"cpu": "8", "memory": "32Gi", "pods": "110"}
    assert result.kubelet_version == "v1.37.0"
    assert len(result.conditions) == 4
    core.read_node.assert_called_once_with("kube-triage-worker", _request_timeout=clients.timeout)


def test_get_node_conditions_reports_not_ready_node() -> None:
    clients, core, _ = make_clients()
    core.read_node.return_value = node({"Ready": "Unknown"})

    result = get_node_conditions(clients, "kube-triage-worker")

    assert isinstance(result, NodeConditions)
    assert result.ready is False


def test_get_node_conditions_returns_error_for_malformed_response() -> None:
    clients, core, _ = make_clients()
    core.read_node.return_value = object()

    result = get_node_conditions(clients, "kube-triage-worker")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.API_ERROR
    assert result.message.startswith("get_node_conditions: unexpected AttributeError")


def test_get_node_conditions_returns_error_for_missing_node() -> None:
    clients, core, _ = make_clients()
    core.read_node.side_effect = api_error(404, 'nodes "gone" not found', "Not Found")

    result = get_node_conditions(clients, "gone")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.NOT_FOUND
    assert "Node gone was not found" in result.message
