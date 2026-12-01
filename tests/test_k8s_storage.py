"""Tests for the PersistentVolumeClaim tool with mocked Kubernetes API responses."""

from kubernetes import client as k8s

from kube_triage_agent.k8s import get_pvc_status
from kube_triage_agent.k8s.models import PersistentVolumeClaimStatus, StorageClassSummary
from kube_triage_agent.results import ErrorKind, ToolError
from tests.builders import api_error, claim, event, make_api, minutes_ago


def test_pending_claim_reports_a_missing_storage_class_and_its_events() -> None:
    clients, mocks = make_api(timeout=3.0)
    mocks.core.read_namespaced_persistent_volume_claim.return_value = claim()
    mocks.storage.read_storage_class.side_effect = api_error(
        404, 'storageclasses.storage.k8s.io "fast" not found', "Not Found"
    )
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(
        items=[
            event(
                "ProvisioningFailed",
                'storageclass.storage.k8s.io "fast" not found',
                last_seen=minutes_ago(1),
                kind="PersistentVolumeClaim",
                name="data",
                count=12,
            )
        ]
    )

    result = get_pvc_status(clients, "demo", "data")

    assert isinstance(result, PersistentVolumeClaimStatus)
    assert (result.phase, result.storage_class) == ("Pending", "fast")
    assert result.requested == "1Gi"
    assert result.capacity is None
    assert result.access_modes == ["ReadWriteOnce"]
    assert isinstance(result.storage_class_details, ToolError)
    assert result.storage_class_details.error is ErrorKind.NOT_FOUND
    assert "StorageClass fast" in result.storage_class_details.message
    assert isinstance(result.events, list)
    assert result.events[0].reason == "ProvisioningFailed"
    assert result.events[0].count == 12
    mocks.core.read_namespaced_persistent_volume_claim.assert_called_once_with(
        "data", "demo", _request_timeout=3.0
    )
    mocks.storage.read_storage_class.assert_called_once_with("fast", _request_timeout=3.0)
    selector = mocks.core.list_namespaced_event.call_args.kwargs["field_selector"]
    assert selector == "involvedObject.kind=PersistentVolumeClaim,involvedObject.name=data"


def test_bound_claim_reports_capacity_and_storage_class() -> None:
    clients, mocks = make_api()
    bound = claim(phase="Bound", storage_class="standard")
    assert bound.spec is not None
    assert bound.status is not None
    bound.spec.volume_name = "pvc-1234"
    bound.status.capacity = {"storage": "1Gi"}
    mocks.core.read_namespaced_persistent_volume_claim.return_value = bound
    mocks.storage.read_storage_class.return_value = k8s.V1StorageClass(
        metadata=k8s.V1ObjectMeta(
            name="standard",
            annotations={"storageclass.kubernetes.io/is-default-class": "true"},
        ),
        provisioner="rancher.io/local-path",
        reclaim_policy="Delete",
        volume_binding_mode="WaitForFirstConsumer",
    )
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    result = get_pvc_status(clients, "demo", "data")

    assert isinstance(result, PersistentVolumeClaimStatus)
    assert result.volume_name == "pvc-1234"
    assert result.capacity == "1Gi"
    assert result.storage_class_details == StorageClassSummary(
        name="standard",
        provisioner="rancher.io/local-path",
        is_default=True,
        reclaim_policy="Delete",
        volume_binding_mode="WaitForFirstConsumer",
    )
    assert result.events == []


def test_claim_without_a_storage_class_reads_no_storage_class() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_persistent_volume_claim.return_value = claim(storage_class="")
    mocks.core.list_namespaced_event.return_value = k8s.CoreV1EventList(items=[])

    result = get_pvc_status(clients, "demo", "data")

    assert isinstance(result, PersistentVolumeClaimStatus)
    assert result.storage_class is None
    assert result.storage_class_details is None
    mocks.storage.read_storage_class.assert_not_called()


def test_claim_events_that_cannot_be_read_are_reported_in_the_result() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_persistent_volume_claim.return_value = claim(storage_class="")
    mocks.core.list_namespaced_event.side_effect = api_error(403, "events is forbidden")

    result = get_pvc_status(clients, "demo", "data")

    assert isinstance(result, PersistentVolumeClaimStatus)
    assert isinstance(result.events, ToolError)
    assert result.events.error is ErrorKind.FORBIDDEN


def test_missing_claim_returns_not_found() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_persistent_volume_claim.side_effect = api_error(
        404, 'persistentvolumeclaims "data" not found', "Not Found"
    )

    result = get_pvc_status(clients, "demo", "data")

    assert isinstance(result, ToolError)
    assert result.error is ErrorKind.NOT_FOUND
    assert "PersistentVolumeClaim demo/data was not found" in result.message
    mocks.core.list_namespaced_event.assert_not_called()


def test_malformed_claim_returns_an_error_result() -> None:
    clients, mocks = make_api()
    mocks.core.read_namespaced_persistent_volume_claim.return_value = object()

    result = get_pvc_status(clients, "demo", "data")

    assert isinstance(result, ToolError)
    assert result.message.startswith("get_pvc_status: unexpected AttributeError")
