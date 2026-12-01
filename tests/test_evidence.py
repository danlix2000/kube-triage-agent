"""Tests for collecting all evidence about a pod."""

from kubernetes import client as k8s

from kube_triage_agent.evidence import gather_pod_evidence
from kube_triage_agent.results import ToolError
from tests.builders import (
    api_error,
    crashloop_pod,
    deployment,
    make_api,
    make_clients,
    owner,
    replica_set,
)


def test_gathers_every_tool_for_a_crash_looping_pod() -> None:
    clients, core, apps = make_clients()
    core.read_namespaced_pod.return_value = crashloop_pod()
    core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])
    core.read_namespaced_pod_log.return_value = "fatal: DATABASE_URL is not set\n"
    core.read_node.side_effect = api_error(403, "nodes is forbidden", "Forbidden")
    apps.read_namespaced_replica_set.return_value = replica_set(
        "payments-api-7fd767d755", "2", "busybox:1.38.0"
    )
    apps.read_namespaced_deployment.return_value = deployment()
    apps.list_namespaced_replica_set.return_value = k8s.V1ReplicaSetList(items=[])

    items = gather_pod_evidence(clients, "demo", "payments-api-7fd767d755-fxhq5")

    assert [item.title for item in items] == [
        "Pod status",
        "Pod events",
        "Logs of container payments-api",
        "Logs of container payments-api (previous instance)",
        "Owner workload",
        "Rollout history",
        "Services that select the pod",
        "Namespace events",
        "Node conditions",
        "Node events",
    ]
    log_calls = core.read_namespaced_pod_log.call_args_list
    assert [call.kwargs["previous"] for call in log_calls] == [False, True]
    assert isinstance(items[-2].result, ToolError)


def test_gathers_the_job_and_volume_claims_of_a_pod() -> None:
    clients, mocks = make_api()
    core = mocks.core
    pod = crashloop_pod("backup-29000000-x7k2p")
    assert pod.metadata is not None
    assert pod.spec is not None
    pod.metadata.owner_references = [owner("Job", "backup-29000000", "uid-job")]
    pod.spec.volumes = [
        k8s.V1Volume(
            name="data",
            persistent_volume_claim=k8s.V1PersistentVolumeClaimVolumeSource(claim_name="data"),
        )
    ]
    core.read_namespaced_pod.return_value = pod
    core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])
    core.read_namespaced_pod_log.return_value = "backup failed\n"
    core.read_node.side_effect = api_error(403, "nodes is forbidden", "Forbidden")
    core.read_namespaced_persistent_volume_claim.side_effect = api_error(
        404, "not found", "Not Found"
    )
    mocks.batch.read_namespaced_job.return_value = k8s.V1Job(
        metadata=k8s.V1ObjectMeta(name="backup-29000000", namespace="demo", uid="uid-job"),
        spec=k8s.V1JobSpec(template=k8s.V1PodTemplateSpec()),
        status=k8s.V1JobStatus(failed=1),
    )

    items = gather_pod_evidence(clients, "demo", "backup-29000000-x7k2p", max_chars=4000)

    titles = [item.title for item in items]
    assert "Job backup-29000000" in titles
    assert "PersistentVolumeClaim data" in titles
    assert "Rollout history" not in titles
    job_call = mocks.batch.read_namespaced_job.call_args
    assert job_call.args == ("backup-29000000", "demo")


def test_gathers_only_pod_independent_tools_when_the_pod_is_gone() -> None:
    clients, core, apps = make_clients()
    core.read_namespaced_pod.side_effect = api_error(404, 'pods "web-1" not found', "Not Found")
    core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    items = gather_pod_evidence(clients, "demo", "web-1")

    assert [item.title for item in items] == ["Pod status", "Pod events", "Namespace events"]
    core.read_namespaced_pod_log.assert_not_called()
    apps.read_namespaced_replica_set.assert_not_called()


def test_fetches_only_current_logs_for_a_container_without_restarts() -> None:
    clients, core, apps = make_clients()
    pod = crashloop_pod()
    assert pod.status is not None
    assert pod.status.container_statuses is not None
    pod.status.container_statuses[0].restart_count = 0
    core.read_namespaced_pod.return_value = pod
    core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])
    core.read_namespaced_pod_log.return_value = "ok\n"
    core.read_node.side_effect = api_error(403, "nodes is forbidden", "Forbidden")
    apps.read_namespaced_replica_set.side_effect = api_error(404, "gone", "Not Found")

    items = gather_pod_evidence(
        clients, "demo", "payments-api-7fd767d755-fxhq5", container="payments-api"
    )

    titles = [item.title for item in items]
    assert "Logs of container payments-api" in titles
    assert not any("previous" in title for title in titles)
    assert "Rollout history" not in titles
