"""Waiting until the demo app of a chaos scenario is healthy, and until a failure is visible.

What to wait for follows from the alert of the scenario: a restarted container for a crash
loop, a Failed condition for a Job, a Pending phase for a claim, and so on. The checks use
the read-only evidence tools of the agent and read calls of its API clients, so waiting
never changes the cluster.
"""

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from kube_triage_agent.agent.subject import (
    CRASH_LOOP_ALERTS,
    KNOWN_ALERTS,
    MEMORY_ALERTS,
    NOT_READY_ALERTS,
    WAITING_ALERTS,
    AlertSubject,
    find_subject,
)
from kube_triage_agent.evaluation.scenarios import Scenario, ScenarioError
from kube_triage_agent.k8s import (
    K8sClients,
    get_autoscaler_status,
    get_pod_events,
    get_pvc_status,
    get_service_endpoints,
)
from kube_triage_agent.k8s.errors import call_api
from kube_triage_agent.k8s.models import ContainerInfo, PodStatus, conditions_from
from kube_triage_agent.k8s.pods import pod_status_from
from kube_triage_agent.results import ToolError

DEFAULT_WAIT_TIMEOUT_SECONDS = 300.0
POLL_INTERVAL_SECONDS = 5.0
# Reasons of a waiting container that are part of a normal start, not a failure.
STARTING_REASONS = frozenset({"ContainerCreating", "PodInitializing"})
SUBJECT_KINDS = ("Job", "PersistentVolumeClaim", "HorizontalPodAutoscaler", "Service")


@dataclass(frozen=True)
class AlertTarget:
    """The object that the alert of a scenario is about, once its failure is visible."""

    namespace: str
    pod: str | None = None
    container: str | None = None
    labels: Mapping[str, str] = field(default_factory=dict)

    def describe(self) -> str:
        """Name the target, such as pod eval-crashloop/payments-api-1 or job_name=backup."""
        if self.pod:
            return f"pod {self.namespace}/{self.pod}"
        named = ", ".join(f"{key}={value}" for key, value in sorted(self.labels.items()))
        return f"{named} in namespace {self.namespace}"


class WaitTimeoutError(RuntimeError):
    """The failure of a scenario did not become visible in time."""


# The target once the failure is visible, or a description of what the cluster shows.
Observation = AlertTarget | str


def _subject(scenario: Scenario) -> AlertSubject | None:
    """Return the object of the alert, or None for an alert about a pod of the workload."""
    if scenario.alert in KNOWN_ALERTS:
        if scenario.alert_labels:
            raise ScenarioError(
                f"{scenario.name}: {scenario.alert} is about a pod, so alert_labels must be empty."
            )
        return None
    subject = find_subject(scenario.alert, scenario.namespace, None, scenario.alert_labels)
    if subject is None or subject.kind not in SUBJECT_KINDS:
        raise ScenarioError(
            f"{scenario.name}: the evaluation cannot wait for the {scenario.alert} alert. Use an "
            "alert about a pod, or alert_labels that name a "
            f"{', '.join(SUBJECT_KINDS[:-1])}, or {SUBJECT_KINDS[-1]}."
        )
    return subject


def failure_signal(scenario: Scenario) -> str:
    """Describe what the evaluation waits for. Raises ScenarioError when it cannot wait."""
    subject = _subject(scenario)
    workload = scenario.workload
    if subject is None:
        if scenario.alert in CRASH_LOOP_ALERTS:
            return f"a container of {workload} restarts"
        if scenario.alert in MEMORY_ALERTS:
            return f"a container of {workload} is OOMKilled"
        if scenario.alert in WAITING_ALERTS:
            return f"a container of {workload} waits after a failed start"
        return f"a running pod of {workload} is not ready and has a warning event"
    if subject.kind == "Job":
        return f"Job {subject.name} fails"
    if subject.kind == "PersistentVolumeClaim":
        return f"PersistentVolumeClaim {subject.name} is Pending with a warning event"
    if subject.kind == "HorizontalPodAutoscaler":
        return f"HorizontalPodAutoscaler {subject.name} runs at its maximum replicas"
    return f"Service {subject.name} has no ready endpoints while a pod of {workload} runs"


def wait_for_failure(
    clients: K8sClients,
    scenario: Scenario,
    *,
    timeout: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
    interval: float = POLL_INTERVAL_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> AlertTarget:
    """Poll the cluster until the failure of the scenario is visible, and return its target.

    Raises WaitTimeoutError with the last observed state when the timeout passes first.
    """
    try:
        return _poll(
            lambda: observe_failure(clients, scenario),
            timeout=timeout,
            interval=interval,
            clock=clock,
            sleep=sleep,
        )
    except WaitTimeoutError as error:
        raise WaitTimeoutError(
            f"{scenario.name}: the failure did not become visible within {timeout:g} "
            f"seconds. Waited until {failure_signal(scenario)}, but {error}."
        ) from None


def wait_until_healthy(
    clients: K8sClients,
    scenario: Scenario,
    *,
    timeout: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
    interval: float = POLL_INTERVAL_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Poll the cluster until every Deployment of the scenario has all replicas available.

    A chaos scenario breaks a healthy app, so its experiment starts only afterwards. Raises
    WaitTimeoutError with the last observed state when the timeout passes first.
    """
    try:
        _poll(
            lambda: _app_health(clients, scenario),
            timeout=timeout,
            interval=interval,
            clock=clock,
            sleep=sleep,
        )
    except WaitTimeoutError as error:
        raise WaitTimeoutError(
            f"{scenario.name}: the demo app did not become healthy within {timeout:g} "
            f"seconds, so the experiment was not applied. {error}."
        ) from None


def _poll[T](
    check: Callable[[], T | str],
    *,
    timeout: float,
    interval: float,
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> T:
    """Call check until it returns a result instead of a description of the state.

    Raises WaitTimeoutError with the last description when the timeout passes first.
    """
    deadline = clock() + timeout
    while True:
        result = check()
        if not isinstance(result, str):
            return result
        remaining = deadline - clock()
        if remaining <= 0:
            raise WaitTimeoutError(result)
        sleep(min(interval, remaining))


def _app_health(clients: K8sClients, scenario: Scenario) -> Literal[True] | str:
    """Return True when every Deployment is available, or describe the first that is not."""
    for document in scenario.documents:
        if document.get("kind") == "Deployment":
            health = _deployment_health(clients, scenario.namespace, document["metadata"]["name"])
            if health is not True:
                return health
    return True


def _deployment_health(clients: K8sClients, namespace: str, name: str) -> Literal[True] | str:
    deployment = call_api(
        f"Deployment {namespace}/{name}",
        lambda: clients.apps.read_namespaced_deployment(
            name, namespace, _request_timeout=clients.timeout
        ),
    )
    if isinstance(deployment, ToolError):
        return deployment.message
    spec = deployment.spec
    wanted = spec.replicas if spec is not None and spec.replicas is not None else 1
    status = deployment.status
    generation = (deployment.metadata.generation if deployment.metadata else None) or 0
    observed = (status.observed_generation if status else None) or 0
    updated = (status.updated_replicas if status else None) or 0
    available = (status.available_replicas if status else None) or 0
    if observed < generation or updated < wanted or available < wanted:
        return f"Deployment {name} has {available} of {wanted} replicas available"
    return True


def observe_failure(clients: K8sClients, scenario: Scenario) -> Observation:
    """Check once whether the failure of the scenario is visible."""
    subject = _subject(scenario)
    if subject is None:
        return _observe_pods(clients, scenario)
    target = AlertTarget(scenario.namespace, labels=dict(scenario.alert_labels))
    if subject.kind == "Job":
        state = _job_state(clients, subject)
    elif subject.kind == "PersistentVolumeClaim":
        state = _claim_state(clients, subject)
    elif subject.kind == "HorizontalPodAutoscaler":
        state = _autoscaler_state(clients, subject)
    else:
        state = _service_state(clients, scenario, subject)
    return target if state is None else state


def _workload_pods(clients: K8sClients, scenario: Scenario) -> list[PodStatus] | ToolError:
    """Return the pods of the workload, whose names start with the workload name."""
    namespace = scenario.namespace
    response = call_api(
        f"Pods in namespace {namespace}",
        lambda: clients.core.list_namespaced_pod(namespace, _request_timeout=clients.timeout),
    )
    if isinstance(response, ToolError):
        return response
    prefix = f"{scenario.workload}-"
    pods = [
        pod_status_from(pod)
        for pod in response.items
        if pod.metadata is not None and (pod.metadata.name or "").startswith(prefix)
    ]
    return sorted(pods, key=lambda pod: pod.name)


def _failed_container(alert: str, pod: PodStatus) -> ContainerInfo | None:
    """Return the first container of the pod that shows the failure of the alert."""
    for container in pod.containers:
        if container.init_container:
            continue
        state = container.state
        if alert in CRASH_LOOP_ALERTS and container.restart_count > 0:
            return container
        if alert in MEMORY_ALERTS and "OOMKilled" in (
            state.reason,
            container.last_termination.reason if container.last_termination else None,
        ):
            return container
        if (
            alert in WAITING_ALERTS
            and state.state == "waiting"
            and state.reason
            and state.reason not in STARTING_REASONS
        ):
            return container
        if (
            alert in NOT_READY_ALERTS
            and pod.phase == "Running"
            and state.state == "running"
            and not container.ready
        ):
            return container
    return None


def _has_warning_event(clients: K8sClients, namespace: str, pod: str) -> bool:
    events = get_pod_events(clients, namespace, pod)
    return not isinstance(events, ToolError) and any(
        event.type == "Warning" for event in events.events
    )


def _describe_pod(pod: PodStatus) -> str:
    containers = ", ".join(
        f"container {container.name} is {container.state.state}"
        + (f" ({container.state.reason})" if container.state.reason else "")
        + f" with {container.restart_count} restarts"
        for container in pod.containers
        if not container.init_container
    )
    return f"pod {pod.name} is {pod.phase or 'in an unknown phase'}" + (
        f" and {containers}" if containers else ""
    )


def _observe_pods(clients: K8sClients, scenario: Scenario) -> Observation:
    pods = _workload_pods(clients, scenario)
    if isinstance(pods, ToolError):
        return pods.message
    if not pods:
        return f"no pod of {scenario.workload} exists yet"
    for pod in pods:
        container = _failed_container(scenario.alert, pod)
        if container is None:
            continue
        if scenario.alert in NOT_READY_ALERTS and not _has_warning_event(
            clients, scenario.namespace, pod.name
        ):
            continue
        return AlertTarget(scenario.namespace, pod=pod.name, container=container.name)
    return ", and ".join(_describe_pod(pod) for pod in pods)


def _job_state(clients: K8sClients, subject: AlertSubject) -> str | None:
    namespace = subject.namespace or ""
    job = call_api(
        f"Job {namespace}/{subject.name}",
        lambda: clients.batch.read_namespaced_job(
            subject.name, namespace, _request_timeout=clients.timeout
        ),
    )
    if isinstance(job, ToolError):
        return job.message
    conditions = conditions_from(job.status.conditions if job.status else None)
    if any(c.type == "Failed" and c.status == "True" for c in conditions):
        return None
    failed = (job.status.failed if job.status else None) or 0
    return f"Job {subject.name} has {failed} failed pods and no Failed condition yet"


def _claim_state(clients: K8sClients, subject: AlertSubject) -> str | None:
    claim = get_pvc_status(clients, subject.namespace or "", subject.name)
    if isinstance(claim, ToolError):
        return claim.message
    warned = isinstance(claim.events, list) and any(e.type == "Warning" for e in claim.events)
    if claim.phase == "Pending" and warned:
        return None
    return f"PersistentVolumeClaim {subject.name} is {claim.phase or 'in an unknown phase'}" + (
        "" if warned else " without a warning event"
    )


def _autoscaler_state(clients: K8sClients, subject: AlertSubject) -> str | None:
    status = get_autoscaler_status(clients, subject.namespace or "", subject.name)
    if isinstance(status, ToolError):
        return status.message
    if status.at_max_replicas:
        return None
    current = "an unknown number" if status.current_replicas is None else status.current_replicas
    return (
        f"HorizontalPodAutoscaler {subject.name} has {current} of at most "
        f"{status.max_replicas} replicas. An autoscaler needs the metrics API, which "
        "make metrics-server installs into the kind cluster"
    )


def _service_state(clients: K8sClients, scenario: Scenario, subject: AlertSubject) -> str | None:
    service = get_service_endpoints(clients, subject.namespace or "", subject.name)
    if isinstance(service, ToolError):
        return service.message
    if service.ready_endpoints:
        return f"Service {subject.name} has {service.ready_endpoints} ready endpoints"
    pods = _workload_pods(clients, scenario)
    if isinstance(pods, ToolError):
        return pods.message
    if any(pod.phase == "Running" for pod in pods):
        return None
    return f"Service {subject.name} has no ready endpoints, but no pod of {scenario.workload} runs"
