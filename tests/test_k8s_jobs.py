"""Tests for the Job and CronJob tools with mocked Kubernetes API responses."""

from typing import Any

from kubernetes import client as k8s

from kube_triage_agent.k8s import get_cronjob_status, get_job_status
from kube_triage_agent.k8s.models import CronJobStatus, JobStatus, PodLogs
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import (
    api_error,
    cron_job,
    event,
    job,
    job_pod,
    make_api,
    minutes_ago,
)


def failing_job_cluster(mocks: Any) -> None:
    """Configure a backup Job with three failed pods, one running pod, and one stray pod."""
    mocks.batch.read_namespaced_job.return_value = job()
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(
        items=[
            job_pod("backup-a", created=minutes_ago(30)),
            job_pod("backup-c", created=minutes_ago(10)),
            job_pod("backup-b", created=minutes_ago(20)),
            job_pod("backup-d", phase="Running", exit_code=None, created=minutes_ago(5)),
            job_pod("other", job_uid="uid-other", created=minutes_ago(1)),
        ]
    )
    mocks.core.read_namespaced_pod_log.side_effect = lambda name, namespace, **_: (
        f"starting {name}\nerror: cannot write to /backup: read-only file system\n"
    )
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(
        items=[
            event(
                "BackoffLimitExceeded",
                "Job has reached the specified backoff limit",
                last_seen=minutes_ago(2),
                kind="Job",
                name="backup-29000000",
            )
        ]
    )


def test_job_status_lists_the_newest_failed_pods_with_their_logs() -> None:
    clients, mocks = make_api(timeout=4.0)
    failing_job_cluster(mocks)

    result = get_job_status(clients, "demo", "backup-29000000", failed_pod_limit=2, tail_lines=5)

    assert isinstance(result, JobStatus)
    assert result.owner == "CronJob/backup"
    assert (result.failed, result.backoff_limit, result.completions) == (3, 2, 1)
    assert result.images == {"backup": "busybox:1.38.0"}
    failed = next(c for c in result.conditions if c.type == "Failed")
    assert failed.reason == "BackoffLimitExceeded"
    assert result.failed_pods_total == 3
    assert isinstance(result.failed_pods, list)
    assert [pod.name for pod in result.failed_pods] == ["backup-c", "backup-b"]
    newest = result.failed_pods[0]
    assert newest.phase == "Failed"
    assert newest.containers[0].state.exit_code == 1
    assert newest.containers[0].spec is None
    log = newest.logs[0]
    assert isinstance(log, PodLogs)
    assert log.previous is False
    assert "read-only file system" in log.text
    assert isinstance(result.events, list)
    assert result.events[0].reason == "BackoffLimitExceeded"

    selector = mocks.core.list_namespaced_pod.call_args.kwargs["label_selector"]
    assert selector == "batch.kubernetes.io/controller-uid=uid-job"
    log_call = mocks.core.read_namespaced_pod_log.call_args_list[0]
    assert log_call.args == ("backup-c", "demo")
    assert log_call.kwargs["tail_lines"] == 5
    assert log_call.kwargs["_request_timeout"] == 4.0
    mocks.batch.read_namespaced_job.assert_called_once_with(
        "backup-29000000", "demo", _request_timeout=4.0
    )


def test_job_status_cuts_long_logs_of_failed_pods() -> None:
    clients, mocks = make_api()
    failing_job_cluster(mocks)
    mocks.core.read_namespaced_pod_log.side_effect = None
    mocks.core.read_namespaced_pod_log.return_value = "\n".join(f"line {i}" for i in range(500))

    result = get_job_status(clients, "demo", "backup-29000000", max_log_chars=200)

    assert isinstance(result, JobStatus)
    assert isinstance(result.failed_pods, list)
    log = result.failed_pods[0].logs[0]
    assert isinstance(log, PodLogs)
    assert log.truncated is True
    assert len(log.text) <= 200
    assert log.text.endswith("line 499")


def test_job_status_reads_the_previous_log_of_a_restarted_container() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.return_value = job(condition=None, active=1, failed=0)
    mocks.core.list_namespaced_pod.return_value = k8s.V1PodList(
        items=[job_pod("backup-a", phase="Running", restarted=True)]
    )
    mocks.core.read_namespaced_pod_log.return_value = "error: connection refused\n"
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    result = get_job_status(clients, "demo", "backup-29000000")

    assert isinstance(result, JobStatus)
    assert isinstance(result.failed_pods, list)
    assert [pod.name for pod in result.failed_pods] == ["backup-a"]
    assert mocks.core.read_namespaced_pod_log.call_args.kwargs["previous"] is True


def test_job_status_keeps_the_job_when_its_pods_cannot_be_listed() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.return_value = job()
    mocks.core.list_namespaced_pod.side_effect = api_error(403, "pods is forbidden", "Forbidden")
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    result = get_job_status(clients, "demo", "backup-29000000")

    assert isinstance(result, JobStatus)
    assert isinstance(result.failed_pods, ToolError)
    assert result.failed_pods.error is ErrorKind.FORBIDDEN
    assert result.failed_pods_total == 0


def test_job_status_reports_a_log_that_is_gone_as_an_error() -> None:
    clients, mocks = make_api()
    failing_job_cluster(mocks)
    mocks.core.read_namespaced_pod_log.side_effect = api_error(404, "not found", "Not Found")

    result = get_job_status(clients, "demo", "backup-29000000", failed_pod_limit=1)

    assert isinstance(result, JobStatus)
    assert isinstance(result.failed_pods, list)
    log = result.failed_pods[0].logs[0]
    assert isinstance(log, ToolError)
    assert log.error is ErrorKind.NOT_FOUND


def test_job_status_of_a_missing_job_is_not_found() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_job.side_effect = api_error(404, "not found", "Not Found")

    result = get_job_status(clients, "demo", "backup-29000000")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.NOT_FOUND
    assert "Job demo/backup-29000000" in result.message
    mocks.core.list_namespaced_pod.assert_not_called()


def test_cronjob_status_lists_its_own_jobs_newest_first() -> None:
    clients, mocks = make_api(timeout=2.0)
    mocks.batch.read_namespaced_cron_job.return_value = cron_job()
    mocks.batch.list_namespaced_job.return_value = k8s.V1JobList(
        items=[
            job("backup-1", uid="u1", created=minutes_ago(90), condition=("Complete", "", "")),
            job("backup-3", uid="u3", created=minutes_ago(30)),
            job("backup-2", uid="u2", created=minutes_ago(60)),
            job("backup-4", uid="u4", created=minutes_ago(1), condition=None, active=1),
            job("manual", uid="u5", cron_job=None, created=minutes_ago(5)),
        ]
    )

    result = get_cronjob_status(clients, "demo", "backup", job_limit=3)

    assert isinstance(result, CronJobStatus)
    assert result.schedule == "*/30 * * * *"
    assert result.concurrency_policy == "Forbid"
    assert result.last_successful_time == minutes_ago(600)
    assert isinstance(result.recent_jobs, list)
    assert [(run.name, run.state) for run in result.recent_jobs] == [
        ("backup-4", "running"),
        ("backup-3", "failed"),
        ("backup-2", "failed"),
    ]
    assert result.recent_jobs[1].reason == "BackoffLimitExceeded"
    mocks.batch.list_namespaced_job.assert_called_once_with("demo", _request_timeout=2.0)


def test_cronjob_status_keeps_the_schedule_when_jobs_cannot_be_listed() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_cron_job.return_value = cron_job()
    mocks.batch.list_namespaced_job.side_effect = api_error(403, "jobs is forbidden", "Forbidden")

    result = get_cronjob_status(clients, "demo", "backup")

    assert isinstance(result, CronJobStatus)
    assert isinstance(result.recent_jobs, ToolError)


def test_cronjob_status_of_a_missing_cronjob_is_not_found() -> None:
    clients, mocks = make_api()
    mocks.batch.read_namespaced_cron_job.side_effect = api_error(404, "not found", "Not Found")

    result = get_cronjob_status(clients, "demo", "backup")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.NOT_FOUND
    mocks.batch.list_namespaced_job.assert_not_called()
