"""Tests for the owner workload and rollout history tools."""

from kubernetes import client as k8s

from kube_triage_agent.k8s import get_owner_workload, get_rollout_history
from kube_triage_agent.k8s.models import OwnerWorkload, RolloutHistory
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import (
    api_error,
    crashloop_pod,
    deployment,
    make_clients,
    minutes_ago,
    owner,
    replica_set,
)


def pod_owned_by(kind: str, name: str) -> k8s.V1Pod:
    pod = crashloop_pod()
    assert pod.metadata is not None
    pod.metadata.owner_references = [owner(kind, name)]
    return pod


def test_owner_workload_resolves_deployment_through_replica_set() -> None:
    clients, core, apps = make_clients()
    core.read_namespaced_pod.return_value = crashloop_pod()
    apps.read_namespaced_replica_set.return_value = replica_set(
        "payments-api-7fd767d755", "2", "busybox:1.38.0"
    )
    apps.read_namespaced_deployment.return_value = deployment()

    result = get_owner_workload(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert isinstance(result, OwnerWorkload)
    assert result.owner_chain == ["ReplicaSet/payments-api-7fd767d755", "Deployment/payments-api"]
    assert result.replica_set == "payments-api-7fd767d755"
    assert result.workload is not None
    assert result.workload.kind == "Deployment"
    assert result.workload.name == "payments-api"
    assert result.workload.desired_replicas == 1
    assert result.workload.ready_replicas == 0
    assert result.workload.revision == 2
    assert result.workload.images == {"payments-api": "busybox:1.38.0"}
    assert result.workload.conditions[0].reason == "MinimumReplicasUnavailable"
    apps.read_namespaced_deployment.assert_called_once_with(
        "payments-api", "demo", _request_timeout=clients.timeout
    )


def test_owner_workload_resolves_stateful_set() -> None:
    clients, core, apps = make_clients()
    core.read_namespaced_pod.return_value = pod_owned_by("StatefulSet", "db")
    apps.read_namespaced_stateful_set.return_value = k8s.V1StatefulSet(
        metadata=k8s.V1ObjectMeta(name="db", namespace="demo"),
        spec=k8s.V1StatefulSetSpec(
            replicas=3,
            service_name="db",
            selector=k8s.V1LabelSelector(match_labels={"app": "db"}),
            template=k8s.V1PodTemplateSpec(
                spec=k8s.V1PodSpec(containers=[k8s.V1Container(name="db", image="postgres:18")])
            ),
        ),
        status=k8s.V1StatefulSetStatus(replicas=3, ready_replicas=2),
    )

    result = get_owner_workload(clients, "demo", "db-0")

    assert isinstance(result, OwnerWorkload)
    assert result.owner_chain == ["StatefulSet/db"]
    assert result.workload is not None
    assert (result.workload.kind, result.workload.desired_replicas) == ("StatefulSet", 3)
    assert result.workload.ready_replicas == 2


def test_owner_workload_resolves_daemon_set() -> None:
    clients, core, apps = make_clients()
    core.read_namespaced_pod.return_value = pod_owned_by("DaemonSet", "log-agent")
    apps.read_namespaced_daemon_set.return_value = k8s.V1DaemonSet(
        metadata=k8s.V1ObjectMeta(name="log-agent", namespace="demo"),
        spec=k8s.V1DaemonSetSpec(
            selector=k8s.V1LabelSelector(match_labels={"app": "log-agent"}),
            template=k8s.V1PodTemplateSpec(
                spec=k8s.V1PodSpec(
                    containers=[k8s.V1Container(name="agent", image="fluent-bit:4.0")]
                )
            ),
        ),
        status=k8s.V1DaemonSetStatus(
            current_number_scheduled=2,
            desired_number_scheduled=2,
            number_misscheduled=0,
            number_ready=1,
        ),
    )

    result = get_owner_workload(clients, "demo", "log-agent-abcde")

    assert isinstance(result, OwnerWorkload)
    assert result.workload is not None
    assert result.workload.kind == "DaemonSet"
    assert (result.workload.desired_replicas, result.workload.ready_replicas) == (2, 1)
    assert result.workload.images == {"agent": "fluent-bit:4.0"}


def test_owner_workload_of_bare_pod_is_empty() -> None:
    clients, core, apps = make_clients()
    pod = crashloop_pod()
    assert pod.metadata is not None
    pod.metadata.owner_references = None
    core.read_namespaced_pod.return_value = pod

    result = get_owner_workload(clients, "demo", "debug")

    assert isinstance(result, OwnerWorkload)
    assert result.owner_chain == []
    assert result.workload is None
    apps.read_namespaced_replica_set.assert_not_called()


def test_owner_workload_of_replica_set_without_deployment() -> None:
    clients, core, apps = make_clients()
    core.read_namespaced_pod.return_value = crashloop_pod()
    standalone = replica_set("payments-api-7fd767d755", "1", "busybox:1.38.0")
    assert standalone.metadata is not None
    standalone.metadata.owner_references = None
    apps.read_namespaced_replica_set.return_value = standalone

    result = get_owner_workload(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert isinstance(result, OwnerWorkload)
    assert result.owner_chain == ["ReplicaSet/payments-api-7fd767d755"]
    assert result.workload is None
    apps.read_namespaced_deployment.assert_not_called()


def test_owner_workload_reports_other_controllers_by_name() -> None:
    clients, core, _ = make_clients()
    core.read_namespaced_pod.return_value = pod_owned_by("Job", "backup-29000000")

    result = get_owner_workload(clients, "demo", "backup-29000000-xyz")

    assert isinstance(result, OwnerWorkload)
    assert result.workload is not None
    assert (result.workload.kind, result.workload.name) == ("Job", "backup-29000000")


def test_owner_workload_returns_error_when_deployment_is_missing() -> None:
    clients, core, apps = make_clients()
    core.read_namespaced_pod.return_value = crashloop_pod()
    apps.read_namespaced_replica_set.return_value = replica_set(
        "payments-api-7fd767d755", "2", "busybox:1.38.0"
    )
    apps.read_namespaced_deployment.side_effect = api_error(404, "not found", "Not Found")

    result = get_owner_workload(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.NOT_FOUND
    assert "Deployment demo/payments-api" in result.message


def test_rollout_history_lists_revisions_newest_first() -> None:
    clients, _, apps = make_clients()
    apps.read_namespaced_deployment.return_value = deployment(revision="3")
    apps.list_namespaced_replica_set.return_value = k8s.V1ReplicaSetList(
        items=[
            replica_set("payments-api-a", "1", "busybox:1.37.0", created=minutes_ago(300)),
            replica_set(
                "payments-api-c",
                "3",
                "busybox:1.38.99",
                created=minutes_ago(4),
                change_cause="kubectl set image deployment/payments-api app=busybox:1.38.99",
                replicas=1,
            ),
            replica_set("payments-api-b", "2", "busybox:1.38.0", created=minutes_ago(120)),
            replica_set("other-x", "9", "nginx:1.29", owner_uid="uid-other"),
        ]
    )

    result = get_rollout_history(clients, "demo", "payments-api", limit=2)

    assert isinstance(result, RolloutHistory)
    assert result.current_revision == 3
    assert [r.revision for r in result.revisions] == [3, 2]
    newest = result.revisions[0]
    assert newest.current is True
    assert newest.replica_set == "payments-api-c"
    assert newest.images == {"payments-api": "busybox:1.38.99"}
    assert newest.change_cause is not None
    assert "busybox:1.38.99" in newest.change_cause
    assert newest.created_at == minutes_ago(4)
    assert result.revisions[1].current is False
    selector = apps.list_namespaced_replica_set.call_args.kwargs["label_selector"]
    assert selector == "app.kubernetes.io/name=payments-api"


def test_rollout_history_returns_error_for_missing_deployment() -> None:
    clients, _, apps = make_clients()
    apps.read_namespaced_deployment.side_effect = api_error(404, "not found", "Not Found")

    result = get_rollout_history(clients, "demo", "payments-api")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.NOT_FOUND
    apps.list_namespaced_replica_set.assert_not_called()
