"""Job and CronJob tools.

The Job tool lists the most recent failed pods of a Job with the last lines of their logs,
because a failed Job often leaves no running pod whose logs could be read later.
"""

from datetime import UTC, datetime

from kubernetes.client import V1Job, V1ObjectMeta, V1Pod

from kube_triage_agent.config import DEFAULT_MAX_TOOL_OUTPUT_CHARS
from kube_triage_agent.k8s.client import K8sClients
from kube_triage_agent.k8s.errors import call_api, guarded
from kube_triage_agent.k8s.events import object_events
from kube_triage_agent.k8s.models import (
    CronJobStatus,
    JobPod,
    JobRun,
    JobRunState,
    JobStatus,
    PodLogs,
    conditions_from,
)
from kube_triage_agent.k8s.pods import get_pod_logs, pod_status_from
from kube_triage_agent.k8s.workloads import controller_reference, template_images
from kube_triage_agent.results import ToolError

JOB_NAME_LABEL = "batch.kubernetes.io/job-name"
DEFAULT_FAILED_POD_LIMIT = 3
DEFAULT_JOB_LOG_TAIL_LINES = 20
DEFAULT_JOB_LOG_CHARS = DEFAULT_MAX_TOOL_OUTPUT_CHARS // 4
DEFAULT_JOB_EVENT_LIMIT = 10
DEFAULT_RECENT_JOB_LIMIT = 5
# Logs are read for at most this many failed containers of each pod.
_MAX_LOG_CONTAINERS = 2
_FAILED_CONDITIONS = frozenset({"Failed", "FailureTarget"})
_EPOCH = datetime.min.replace(tzinfo=UTC)


def _created(metadata: V1ObjectMeta | None) -> datetime:
    return (metadata.creation_timestamp if metadata else None) or _EPOCH


def _owned_by(metadata: V1ObjectMeta | None, uid: str) -> bool:
    owners = (metadata.owner_references if metadata else None) or []
    return any(owner.uid == uid for owner in owners)


def _failed_containers(pod: V1Pod) -> list[tuple[str, bool]] | None:
    """Return the failed containers of a pod, or None when the pod has not failed.

    Each container comes with whether the log of its previous instance holds the failure.
    A container that terminated with a non-zero exit code failed in its current instance.
    A container that restarted after a non-zero exit code, as with the OnFailure restart
    policy, failed in its previous instance.
    """
    status = pod.status
    if status is None:
        return None
    failed: list[tuple[str, bool]] = []
    for container in [*(status.init_container_statuses or []), *(status.container_statuses or [])]:
        current = container.state.terminated if container.state else None
        last = container.last_state.terminated if container.last_state else None
        if current is not None and current.exit_code != 0:
            failed.append((container.name, False))
        elif last is not None and last.exit_code != 0:
            failed.append((container.name, True))
    if status.phase == "Failed" and not failed and pod.spec is not None:
        # A pod stopped by a deadline or an eviction may report no exit code.
        failed = [(container.name, False) for container in pod.spec.containers]
    if failed or status.phase == "Failed":
        return failed
    return None


def _job_pod(
    clients: K8sClients,
    namespace: str,
    pod: V1Pod,
    containers: list[tuple[str, bool]],
    tail_lines: int,
    max_log_chars: int,
    timeout: float,
) -> JobPod:
    status = pod_status_from(pod)
    logs: list[PodLogs | ToolError] = [
        get_pod_logs(
            clients,
            namespace,
            status.name,
            container=container,
            tail_lines=tail_lines,
            previous=previous,
            max_chars=max_log_chars,
            timeout=timeout,
        )
        for container, previous in containers[:_MAX_LOG_CONTAINERS]
    ]
    return JobPod(
        name=status.name,
        phase=status.phase,
        reason=status.reason,
        message=status.message,
        node_name=status.node_name,
        created_at=status.created_at,
        # The specs are left out to keep the result compact. get_pod_status shows them.
        containers=[c.model_copy(update={"spec": None}) for c in status.containers],
        logs=logs,
    )


def _job_pods(
    clients: K8sClients, job: V1Job, namespace: str, name: str, timeout: float
) -> list[V1Pod] | ToolError:
    """List the pods of a Job by the selector of the Job, or by the job name label."""
    selector = job.spec.selector if job.spec else None
    labels = (selector.match_labels if selector else None) or {}
    label_selector = ",".join(f"{key}={value}" for key, value in sorted(labels.items()))
    response = call_api(
        f"Pods of Job {namespace}/{name}",
        lambda: clients.core.list_namespaced_pod(
            namespace,
            label_selector=label_selector or f"{JOB_NAME_LABEL}={name}",
            _request_timeout=timeout,
        ),
    )
    if isinstance(response, ToolError):
        return response
    uid = job.metadata.uid if job.metadata else None
    return [pod for pod in response.items if uid is None or _owned_by(pod.metadata, uid)]


@guarded
def get_job_status(
    clients: K8sClients,
    namespace: str,
    name: str,
    *,
    failed_pod_limit: int = DEFAULT_FAILED_POD_LIMIT,
    tail_lines: int = DEFAULT_JOB_LOG_TAIL_LINES,
    max_log_chars: int = DEFAULT_JOB_LOG_CHARS,
    event_limit: int = DEFAULT_JOB_EVENT_LIMIT,
    timeout: float | None = None,
) -> JobStatus | ToolError:
    """Return the progress, conditions, recent failed pods, and events of a Job.

    Each failed pod comes with the last tail_lines lines of the log of each failed container,
    cut to max_log_chars characters.
    """
    timeout = timeout or clients.timeout
    job = call_api(
        f"Job {namespace}/{name}",
        lambda: clients.batch.read_namespaced_job(name, namespace, _request_timeout=timeout),
    )
    if isinstance(job, ToolError):
        return job

    failed_pods: list[JobPod] | ToolError
    failed_total = 0
    pods = _job_pods(clients, job, namespace, name, timeout)
    if isinstance(pods, ToolError):
        failed_pods = pods
    else:
        failing = [
            (pod, containers) for pod in pods if (containers := _failed_containers(pod)) is not None
        ]
        failing.sort(key=lambda item: _created(item[0].metadata), reverse=True)
        failed_total = len(failing)
        failed_pods = [
            _job_pod(clients, namespace, pod, containers, tail_lines, max_log_chars, timeout)
            for pod, containers in failing[:failed_pod_limit]
        ]

    events = object_events(clients, namespace, "Job", name, timeout)
    spec = job.spec
    status = job.status
    owner = controller_reference(job.metadata)
    return JobStatus(
        namespace=namespace,
        name=name,
        owner=f"{owner.kind}/{owner.name}" if owner else None,
        created_at=job.metadata.creation_timestamp if job.metadata else None,
        start_time=status.start_time if status else None,
        completion_time=status.completion_time if status else None,
        suspended=bool(spec.suspend) if spec else False,
        completions=spec.completions if spec else None,
        parallelism=spec.parallelism if spec else None,
        backoff_limit=spec.backoff_limit if spec else None,
        active_deadline_seconds=spec.active_deadline_seconds if spec else None,
        active=(status.active or 0) if status else 0,
        succeeded=(status.succeeded or 0) if status else 0,
        failed=(status.failed or 0) if status else 0,
        images=template_images(spec.template if spec else None),
        conditions=conditions_from(status.conditions if status else None),
        failed_pods_total=failed_total,
        failed_pods=failed_pods,
        events=events if isinstance(events, ToolError) else events[-event_limit:],
    )


def _job_state(job: V1Job) -> tuple[JobRunState, str | None]:
    """Return the state of a Job from its conditions, and the reason when it failed."""
    status = job.status
    conditions = [c for c in ((status.conditions if status else None) or []) if c.status == "True"]
    if failed := next((c for c in conditions if c.type in _FAILED_CONDITIONS), None):
        return "failed", failed.reason
    if any(c.type == "Complete" for c in conditions):
        return "complete", None
    if any(c.type == "Suspended" for c in conditions):
        return "suspended", None
    if status is not None and status.active:
        return "running", None
    return "pending", None


def _job_run(job: V1Job) -> JobRun:
    status = job.status
    state, reason = _job_state(job)
    return JobRun(
        name=(job.metadata.name if job.metadata else None) or "",
        state=state,
        reason=reason,
        created_at=job.metadata.creation_timestamp if job.metadata else None,
        completion_time=status.completion_time if status else None,
        active=(status.active or 0) if status else 0,
        succeeded=(status.succeeded or 0) if status else 0,
        failed=(status.failed or 0) if status else 0,
    )


@guarded
def get_cronjob_status(
    clients: K8sClients,
    namespace: str,
    name: str,
    *,
    job_limit: int = DEFAULT_RECENT_JOB_LIMIT,
    timeout: float | None = None,
) -> CronJobStatus | ToolError:
    """Return the schedule of a CronJob, when it last ran and succeeded, and its recent Jobs."""
    timeout = timeout or clients.timeout
    cron_job = call_api(
        f"CronJob {namespace}/{name}",
        lambda: clients.batch.read_namespaced_cron_job(name, namespace, _request_timeout=timeout),
    )
    if isinstance(cron_job, ToolError):
        return cron_job

    recent: list[JobRun] | ToolError
    jobs = call_api(
        f"Jobs of CronJob {namespace}/{name}",
        lambda: clients.batch.list_namespaced_job(namespace, _request_timeout=timeout),
    )
    if isinstance(jobs, ToolError):
        recent = jobs
    else:
        uid = cron_job.metadata.uid if cron_job.metadata else None
        owned = [job for job in jobs.items if uid is not None and _owned_by(job.metadata, uid)]
        owned.sort(key=lambda job: _created(job.metadata), reverse=True)
        recent = [_job_run(job) for job in owned[:job_limit]]

    spec = cron_job.spec
    status = cron_job.status
    return CronJobStatus(
        namespace=namespace,
        name=name,
        schedule=spec.schedule if spec else "",
        time_zone=spec.time_zone if spec else None,
        suspended=bool(spec.suspend) if spec else False,
        concurrency_policy=spec.concurrency_policy if spec else None,
        starting_deadline_seconds=spec.starting_deadline_seconds if spec else None,
        last_schedule_time=status.last_schedule_time if status else None,
        last_successful_time=status.last_successful_time if status else None,
        active_jobs=[ref.name for ref in ((status.active if status else None) or []) if ref.name],
        recent_jobs=recent,
    )
