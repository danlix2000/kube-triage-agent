"""Tests for waiting until the failure of a scenario is visible, with mocked API clients."""

from typing import Any

import pytest
from kubernetes import client as k8s

from kube_triage_agent.agent.models import RootCauseCategory
from kube_triage_agent.evaluation import (
    ScenarioError,
    WaitTimeoutError,
    wait_for_failure,
    wait_until_healthy,
)
from kube_triage_agent.evaluation.waiting import AlertTarget, failure_signal, observe_failure
from tests.builders import (
    api_error,
    autoscaler,
    available_deployment,
    chaos_eval_scenario,
    claim,
    crashloop_pod,
    endpoint,
    endpoint_slice,
    eval_scenario,
    event,
    job,
    make_api,
    minutes_ago,
    oomkilled_pod,
    service,
)

CRASHLOOP = eval_scenario()
NAMESPACE = CRASHLOOP.namespace


class FakeTime:
    """A clock that advances only when the code sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def pods(*items: k8s.V1Pod) -> k8s.V1PodList:
    return k8s.V1PodList(items=list(items))


def healthy_pod(name: str = "payments-api-7fd767d755-fxhq5") -> k8s.V1Pod:
    """A running and ready pod without restarts."""
    pod = crashloop_pod(name)
    assert pod.status is not None
    pod.status.container_statuses = [
        k8s.V1ContainerStatus(
            name="payments-api",
            image="busybox:1.38.0",
            image_id="",
            ready=True,
            restart_count=0,
            state=k8s.V1ContainerState(running=k8s.V1ContainerStateRunning()),
        )
    ]
    return pod


def waiting_pod(reason: str, name: str = "frontend-5c9d8f7b6-x2k4q") -> k8s.V1Pod:
    pod = healthy_pod(name)
    assert pod.status is not None
    assert pod.status.container_statuses is not None
    pod.status.phase = "Pending"
    status = pod.status.container_statuses[0]
    status.ready = False
    status.state = k8s.V1ContainerState(waiting=k8s.V1ContainerStateWaiting(reason=reason))
    return pod


def not_ready_pod(name: str = "catalog-api-6b8f9d7c5-p9m2n") -> k8s.V1Pod:
    pod = healthy_pod(name)
    assert pod.status is not None
    assert pod.status.container_statuses is not None
    pod.status.container_statuses[0].ready = False
    return pod


def unhealthy_event(pod: str) -> k8s.CoreV1EventList:
    return k8s.CoreV1EventList(
        items=[
            event(
                "Unhealthy",
                "Readiness probe failed: connection refused",
                last_seen=minutes_ago(0),
                name=pod,
            )
        ]
    )


# pods of a Deployment


def test_a_crash_loop_is_visible_once_a_container_restarted() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_pod.return_value = pods(
        healthy_pod("payments-api-worker-1"), crashloop_pod()
    )

    target = observe_failure(clients, CRASHLOOP)

    assert target == AlertTarget(
        NAMESPACE, pod="payments-api-7fd767d755-fxhq5", container="payments-api"
    )
    assert target.describe() == "pod eval-crashloop/payments-api-7fd767d755-fxhq5"
    mocks.core.list_namespaced_pod.assert_called_once_with(NAMESPACE, _request_timeout=7.0)


def test_a_crash_loop_is_not_visible_before_a_restart() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_pod.return_value = pods(healthy_pod())

    observation = observe_failure(clients, CRASHLOOP)

    assert observation == (
        "pod payments-api-7fd767d755-fxhq5 is Running and container payments-api is running "
        "with 0 restarts"
    )


def test_the_observation_of_several_pods_joins_them_without_a_semicolon() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_pod.return_value = pods(
        healthy_pod("payments-api-7fd767d755-fxhq5"), healthy_pod("payments-api-7fd767d755-k2m9p")
    )

    observation = observe_failure(clients, CRASHLOOP)

    assert observation == (
        "pod payments-api-7fd767d755-fxhq5 is Running and container payments-api is running "
        "with 0 restarts, and pod payments-api-7fd767d755-k2m9p is Running and container "
        "payments-api is running with 0 restarts"
    )


def test_pods_of_other_workloads_are_ignored() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_pod.return_value = pods(crashloop_pod("orders-api-1"))

    assert observe_failure(clients, CRASHLOOP) == "no pod of payments-api exists yet"


def test_an_oom_kill_is_visible_in_the_last_termination() -> None:
    clients, mocks = make_api()
    scenario = eval_scenario("oomkilled", alert="ContainerOOMKilled", workload="report-generator")
    mocks.core.list_namespaced_pod.return_value = pods(oomkilled_pod())

    target = observe_failure(clients, scenario)

    assert isinstance(target, AlertTarget)
    assert target.pod == "report-generator-86f4766f68-7ps7v"


def test_a_restart_without_oom_kill_is_not_an_oom_failure() -> None:
    clients, mocks = make_api()
    scenario = eval_scenario("oomkilled", alert="ContainerOOMKilled", workload="payments-api")
    mocks.core.list_namespaced_pod.return_value = pods(crashloop_pod())

    assert not isinstance(observe_failure(clients, scenario), AlertTarget)


@pytest.mark.parametrize(
    ("reason", "visible"),
    [("ImagePullBackOff", True), ("ErrImagePull", True), ("ContainerCreating", False)],
)
def test_a_failed_image_pull_is_visible_in_the_waiting_reason(reason: str, visible: bool) -> None:
    clients, mocks = make_api()
    scenario = eval_scenario("imagepull", alert="ContainerImagePullFailing", workload="frontend")
    mocks.core.list_namespaced_pod.return_value = pods(waiting_pod(reason))

    observation = observe_failure(clients, scenario)

    assert isinstance(observation, AlertTarget) is visible
    if not visible:
        assert "is waiting (ContainerCreating)" in str(observation)


def test_a_not_ready_pod_is_visible_once_a_probe_failed() -> None:
    clients, mocks = make_api()
    scenario = eval_scenario("readiness-failure", alert="PodNotReady", workload="catalog-api")
    pod = not_ready_pod()
    mocks.core.list_namespaced_pod.return_value = pods(pod)
    mocks.core.list_namespaced_event.return_value = unhealthy_event("catalog-api-6b8f9d7c5-p9m2n")

    target = observe_failure(clients, scenario)

    assert target == AlertTarget(
        scenario.namespace, pod="catalog-api-6b8f9d7c5-p9m2n", container="payments-api"
    )


def test_a_not_ready_pod_without_a_warning_is_still_starting() -> None:
    clients, mocks = make_api()
    scenario = eval_scenario("readiness-failure", alert="PodNotReady", workload="catalog-api")
    mocks.core.list_namespaced_pod.return_value = pods(not_ready_pod())
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    assert not isinstance(observe_failure(clients, scenario), AlertTarget)


def test_an_api_error_is_reported_as_the_observation() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_pod.side_effect = api_error(403, "pods is forbidden")

    assert "forbidden" in str(observe_failure(clients, CRASHLOOP))


# objects that alert labels name

JOB_FAILURE = eval_scenario(
    "job-failure",
    alert="JobFailed",
    workload="invoice-export",
    categories=(RootCauseCategory.JOB_FAILURE,),
    alert_labels={"job_name": "invoice-export"},
)


def test_a_job_failure_is_visible_in_the_failed_condition() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.return_value = job("invoice-export", cron_job=None)

    target = observe_failure(clients, JOB_FAILURE)

    assert target == AlertTarget("eval-job-failure", labels={"job_name": "invoice-export"})
    assert target.describe() == "job_name=invoice-export in namespace eval-job-failure"
    mocks.batch.read_namespaced_job.assert_called_once_with(
        "invoice-export", "eval-job-failure", _request_timeout=7.0
    )


def test_a_job_that_still_retries_has_not_failed() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.return_value = job(
        "invoice-export", cron_job=None, failed=1, condition=None, active=1
    )

    observation = observe_failure(clients, JOB_FAILURE)

    assert observation == "Job invoice-export has 1 failed pods and no Failed condition yet"


def test_a_missing_job_is_reported() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.side_effect = api_error(404, "not found", "Not Found")

    assert "Job eval-job-failure/invoice-export" in str(observe_failure(clients, JOB_FAILURE))


PVC_PENDING = eval_scenario(
    "pvc-pending",
    alert="PersistentVolumeClaimPending",
    workload="ledger-db",
    alert_labels={"persistentvolumeclaim": "ledger-data"},
)


def configure_claim(mocks: Any, *, phase: str, warned: bool) -> None:
    mocks.core.read_namespaced_persistent_volume_claim.return_value = claim(
        "ledger-data", phase=phase, storage_class="fast-ssd"
    )
    mocks.storage.read_storage_class.side_effect = api_error(404, "not found", "Not Found")
    items = (
        [
            event(
                "ProvisioningFailed",
                'storageclass.storage.k8s.io "fast-ssd" not found',
                last_seen=minutes_ago(0),
                kind="PersistentVolumeClaim",
                name="ledger-data",
            )
        ]
        if warned
        else []
    )
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=items)


def test_a_pending_claim_is_visible_with_its_warning_event() -> None:
    clients, mocks = make_api()
    configure_claim(mocks, phase="Pending", warned=True)

    assert observe_failure(clients, PVC_PENDING) == AlertTarget(
        "eval-pvc-pending", labels={"persistentvolumeclaim": "ledger-data"}
    )


@pytest.mark.parametrize(
    ("phase", "warned", "observation"),
    [
        ("Pending", False, "PersistentVolumeClaim ledger-data is Pending without a warning event"),
        ("Bound", True, "PersistentVolumeClaim ledger-data is Bound"),
    ],
)
def test_a_claim_without_a_visible_failure_is_described(
    phase: str, warned: bool, observation: str
) -> None:
    clients, mocks = make_api()
    configure_claim(mocks, phase=phase, warned=warned)

    assert observe_failure(clients, PVC_PENDING) == observation


HPA_MAXED = eval_scenario(
    "hpa-maxed",
    alert="HorizontalPodAutoscalerMaxedOut",
    workload="search-indexer",
    alert_labels={"horizontalpodautoscaler": "search-indexer"},
)


def test_an_autoscaler_at_its_maximum_is_visible() -> None:
    clients, mocks = make_api()
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.return_value = autoscaler(
        "search-indexer", current=2, desired=2, max_replicas=2
    )

    assert isinstance(observe_failure(clients, HPA_MAXED), AlertTarget)


def test_an_autoscaler_below_its_maximum_mentions_the_metrics_api() -> None:
    clients, mocks = make_api()
    mocks.autoscaling.read_namespaced_horizontal_pod_autoscaler.return_value = autoscaler(
        "search-indexer", current=1, desired=1, max_replicas=2
    )

    observation = observe_failure(clients, HPA_MAXED)

    assert str(observation).startswith("HorizontalPodAutoscaler search-indexer has 1 of at most 2")
    assert "make metrics-server" in str(observation)


NO_ENDPOINTS = eval_scenario(
    "no-endpoints",
    alert="ServiceWithoutReadyEndpoints",
    workload="payments-api",
    alert_labels={"service": "pricing-api"},
)


def configure_service(mocks: Any, *endpoints: Any, workload_pods: k8s.V1PodList) -> None:
    mocks.core.read_namespaced_service.return_value = service(
        "pricing-api", {"app.kubernetes.io/name": "pricing-api"}
    )
    mocks.discovery.list_namespaced_endpoint_slice.return_value = k8s.V1EndpointSliceList(
        items=[endpoint_slice("pricing-api", *endpoints)]
    )
    mocks.core.list_namespaced_pod.return_value = workload_pods


def test_a_service_without_endpoints_is_visible_once_its_client_runs() -> None:
    clients, mocks = make_api()
    configure_service(mocks, workload_pods=pods(not_ready_pod("payments-api-1")))

    assert observe_failure(clients, NO_ENDPOINTS) == AlertTarget(
        "eval-no-endpoints", labels={"service": "pricing-api"}
    )


@pytest.mark.parametrize(
    ("ready", "workload_pods", "observation"),
    [
        (True, pods(), "Service pricing-api has 1 ready endpoints"),
        (
            False,
            pods(),
            "Service pricing-api has no ready endpoints, but no pod of payments-api runs",
        ),
    ],
)
def test_a_service_without_a_visible_failure_is_described(
    ready: bool, workload_pods: k8s.V1PodList, observation: str
) -> None:
    clients, mocks = make_api()
    endpoints = [endpoint("pricing-api-1")] if ready else []
    configure_service(mocks, *endpoints, workload_pods=workload_pods)

    assert observe_failure(clients, NO_ENDPOINTS) == observation


# supported alerts


def test_every_alert_family_has_a_signal() -> None:
    assert failure_signal(CRASHLOOP) == "a container of payments-api restarts"
    assert failure_signal(JOB_FAILURE) == "Job invoice-export fails"
    assert failure_signal(PVC_PENDING) == (
        "PersistentVolumeClaim ledger-data is Pending with a warning event"
    )
    assert failure_signal(HPA_MAXED) == (
        "HorizontalPodAutoscaler search-indexer runs at its maximum replicas"
    )


def test_an_alert_about_a_pod_takes_no_labels() -> None:
    scenario = eval_scenario(alert_labels={"job_name": "backup"})

    with pytest.raises(ScenarioError, match="alert_labels must be empty"):
        failure_signal(scenario)


@pytest.mark.parametrize(
    ("alert", "labels"),
    [("JobFailed", {}), ("KubeNodeNotReady", {"node": "worker"}), ("Custom", {"cronjob": "x"})],
)
def test_an_alert_without_a_supported_object_is_rejected(
    alert: str, labels: dict[str, str]
) -> None:
    with pytest.raises(ScenarioError, match="cannot wait for the"):
        failure_signal(eval_scenario(alert=alert, alert_labels=labels))


# polling


def test_wait_for_failure_polls_until_the_failure_is_visible() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_pod.side_effect = [
        pods(),
        pods(healthy_pod()),
        pods(crashloop_pod()),
    ]
    time = FakeTime()

    target = wait_for_failure(
        clients, CRASHLOOP, timeout=60, interval=5, clock=time.clock, sleep=time.sleep
    )

    assert target.pod == "payments-api-7fd767d755-fxhq5"
    assert time.sleeps == [5, 5]


def test_wait_for_failure_stops_at_the_timeout_with_the_last_state() -> None:
    clients, mocks = make_api()
    mocks.core.list_namespaced_pod.return_value = pods()
    time = FakeTime()

    with pytest.raises(WaitTimeoutError) as raised:
        wait_for_failure(
            clients, CRASHLOOP, timeout=12, interval=5, clock=time.clock, sleep=time.sleep
        )

    assert str(raised.value) == (
        "crashloop: the failure did not become visible within 12 seconds. Waited until a "
        "container of payments-api restarts, but no pod of payments-api exists yet."
    )
    assert time.sleeps == [5, 5, 2]


# the demo app of a chaos scenario


def test_wait_until_healthy_returns_once_every_deployment_is_available() -> None:
    clients, mocks = make_api()
    mocks.apps.read_namespaced_deployment.side_effect = [
        available_deployment(available=0),
        available_deployment(),
    ]
    time = FakeTime()

    wait_until_healthy(clients, chaos_eval_scenario(), clock=time.clock, sleep=time.sleep)

    assert time.sleeps == [5.0]
    mocks.apps.read_namespaced_deployment.assert_called_with(
        "payments-api", "eval-container-kill", _request_timeout=clients.timeout
    )


def test_wait_until_healthy_waits_for_the_current_generation() -> None:
    clients, mocks = make_api()
    stale = available_deployment()
    assert stale.status is not None
    stale.status.observed_generation = 1
    mocks.apps.read_namespaced_deployment.side_effect = [stale, available_deployment()]
    time = FakeTime()

    wait_until_healthy(clients, chaos_eval_scenario(), clock=time.clock, sleep=time.sleep)

    assert time.sleeps == [5.0]


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        (
            available_deployment(available=0),
            "Deployment payments-api has 0 of 1 replicas available",
        ),
        (api_error(404, "deployments.apps not found"), "not found"),
    ],
)
def test_wait_until_healthy_reports_the_last_state(answer: Any, state: str) -> None:
    clients, mocks = make_api()
    if isinstance(answer, Exception):
        mocks.apps.read_namespaced_deployment.side_effect = answer
    else:
        mocks.apps.read_namespaced_deployment.return_value = answer
    time = FakeTime()

    with pytest.raises(WaitTimeoutError) as raised:
        wait_until_healthy(
            clients, chaos_eval_scenario(), timeout=12, clock=time.clock, sleep=time.sleep
        )

    message = str(raised.value)
    assert message.startswith(
        "container-kill: the demo app did not become healthy within 12 seconds, so the "
        "experiment was not applied."
    )
    assert state in message
    assert time.sleeps == [5.0, 5.0, 2.0]
