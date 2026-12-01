"""PersistentVolumeClaim tool, with the StorageClass and the events of the claim."""

from kubernetes.client import V1StorageClass

from kube_triage_agent.k8s.client import K8sClients
from kube_triage_agent.k8s.errors import call_api, guarded
from kube_triage_agent.k8s.events import object_events
from kube_triage_agent.k8s.models import (
    PersistentVolumeClaimStatus,
    StorageClassSummary,
    conditions_from,
)
from kube_triage_agent.results import ToolError

DEFAULT_CLAIM_EVENT_LIMIT = 10
DEFAULT_CLASS_ANNOTATION = "storageclass.kubernetes.io/is-default-class"


@guarded
def get_pvc_status(
    clients: K8sClients,
    namespace: str,
    name: str,
    *,
    event_limit: int = DEFAULT_CLAIM_EVENT_LIMIT,
    timeout: float | None = None,
) -> PersistentVolumeClaimStatus | ToolError:
    """Return the phase and size of a PersistentVolumeClaim, its StorageClass, and its events.

    A StorageClass that does not exist is reported in the result, because it is a common
    reason for a claim that stays Pending.
    """
    timeout = timeout or clients.timeout
    claim = call_api(
        f"PersistentVolumeClaim {namespace}/{name}",
        lambda: clients.core.read_namespaced_persistent_volume_claim(
            name, namespace, _request_timeout=timeout
        ),
    )
    if isinstance(claim, ToolError):
        return claim

    spec = claim.spec
    status = claim.status
    class_name = spec.storage_class_name if spec else None
    details: StorageClassSummary | ToolError | None = None
    if class_name:
        storage_class = call_api(
            f"StorageClass {class_name}",
            lambda: clients.storage.read_storage_class(class_name, _request_timeout=timeout),
        )
        details = (
            storage_class
            if isinstance(storage_class, ToolError)
            else _storage_class_summary(storage_class)
        )

    events = object_events(clients, namespace, "PersistentVolumeClaim", name, timeout)
    requests = (spec.resources.requests if spec and spec.resources else None) or {}
    capacity = (status.capacity if status else None) or {}
    return PersistentVolumeClaimStatus(
        namespace=namespace,
        name=name,
        phase=status.phase if status else None,
        storage_class=class_name or None,
        volume_name=(spec.volume_name if spec else None) or None,
        volume_mode=spec.volume_mode if spec else None,
        access_modes=list((spec.access_modes if spec else None) or []),
        requested=str(requests["storage"]) if "storage" in requests else None,
        capacity=str(capacity["storage"]) if "storage" in capacity else None,
        created_at=claim.metadata.creation_timestamp if claim.metadata else None,
        conditions=conditions_from(status.conditions if status else None),
        storage_class_details=details,
        events=events if isinstance(events, ToolError) else events[-event_limit:],
    )


def _storage_class_summary(storage_class: V1StorageClass) -> StorageClassSummary:
    metadata = storage_class.metadata
    annotations = (metadata.annotations if metadata else None) or {}
    return StorageClassSummary(
        name=(metadata.name if metadata else None) or "",
        provisioner=storage_class.provisioner,
        is_default=annotations.get(DEFAULT_CLASS_ANNOTATION) == "true",
        reclaim_policy=storage_class.reclaim_policy,
        volume_binding_mode=storage_class.volume_binding_mode,
        allow_volume_expansion=storage_class.allow_volume_expansion,
    )
