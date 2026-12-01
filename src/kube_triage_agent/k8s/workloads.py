"""Tools that resolve a pod to its controller and list the rollout history of a Deployment."""

from kubernetes.client import (
    V1DaemonSet,
    V1Deployment,
    V1ObjectMeta,
    V1OwnerReference,
    V1PodTemplateSpec,
    V1ReplicaSet,
    V1StatefulSet,
)

from kube_triage_agent.k8s.client import K8sClients
from kube_triage_agent.k8s.errors import call_api, guarded
from kube_triage_agent.k8s.models import (
    OwnerWorkload,
    RolloutHistory,
    RolloutRevision,
    WorkloadSummary,
    conditions_from,
)
from kube_triage_agent.k8s.pods import read_pod
from kube_triage_agent.results import ErrorKind, ToolError

REVISION_ANNOTATION = "deployment.kubernetes.io/revision"
CHANGE_CAUSE_ANNOTATION = "kubernetes.io/change-cause"
DEFAULT_ROLLOUT_LIMIT = 5


def controller_reference(metadata: V1ObjectMeta | None) -> V1OwnerReference | None:
    """Return the owner reference that controls an object, if any."""
    owners = (metadata.owner_references if metadata else None) or []
    for owner in owners:
        if owner.controller:
            return owner
    return owners[0] if owners else None


def _revision(metadata: V1ObjectMeta | None) -> int | None:
    value = ((metadata.annotations if metadata else None) or {}).get(REVISION_ANNOTATION)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def template_images(template: V1PodTemplateSpec | None) -> dict[str, str]:
    if template is None or template.spec is None:
        return {}
    return {c.name: c.image or "" for c in template.spec.containers}


def _deployment_summary(deployment: V1Deployment) -> WorkloadSummary:
    status = deployment.status
    spec = deployment.spec
    return WorkloadSummary(
        kind="Deployment",
        name=(deployment.metadata.name if deployment.metadata else None) or "",
        desired_replicas=spec.replicas if spec else None,
        ready_replicas=(status.ready_replicas or 0) if status else None,
        updated_replicas=(status.updated_replicas or 0) if status else None,
        available_replicas=(status.available_replicas or 0) if status else None,
        revision=_revision(deployment.metadata),
        images=template_images(spec.template if spec else None),
        created_at=deployment.metadata.creation_timestamp if deployment.metadata else None,
        conditions=conditions_from(status.conditions if status else None),
    )


def _stateful_set_summary(stateful_set: V1StatefulSet) -> WorkloadSummary:
    status = stateful_set.status
    spec = stateful_set.spec
    return WorkloadSummary(
        kind="StatefulSet",
        name=(stateful_set.metadata.name if stateful_set.metadata else None) or "",
        desired_replicas=spec.replicas if spec else None,
        ready_replicas=(status.ready_replicas or 0) if status else None,
        updated_replicas=(status.updated_replicas or 0) if status else None,
        available_replicas=(status.available_replicas or 0) if status else None,
        images=template_images(spec.template if spec else None),
        created_at=stateful_set.metadata.creation_timestamp if stateful_set.metadata else None,
        conditions=conditions_from(status.conditions if status else None),
    )


def _daemon_set_summary(daemon_set: V1DaemonSet) -> WorkloadSummary:
    status = daemon_set.status
    spec = daemon_set.spec
    return WorkloadSummary(
        kind="DaemonSet",
        name=(daemon_set.metadata.name if daemon_set.metadata else None) or "",
        desired_replicas=status.desired_number_scheduled if status else None,
        ready_replicas=status.number_ready if status else None,
        updated_replicas=(status.updated_number_scheduled or 0) if status else None,
        available_replicas=(status.number_available or 0) if status else None,
        images=template_images(spec.template if spec else None),
        created_at=daemon_set.metadata.creation_timestamp if daemon_set.metadata else None,
        conditions=conditions_from(status.conditions if status else None),
    )


@guarded
def get_owner_workload(
    clients: K8sClients, namespace: str, name: str, *, timeout: float | None = None
) -> OwnerWorkload | ToolError:
    """Resolve a pod to its ReplicaSet and Deployment, or to its StatefulSet or DaemonSet."""
    timeout = timeout or clients.timeout
    pod = read_pod(clients, namespace, name, timeout)
    if isinstance(pod, ToolError):
        return pod

    owner = controller_reference(pod.metadata)
    if owner is None:
        return OwnerWorkload(namespace=namespace, pod=name, owner_chain=[])
    chain = [f"{owner.kind}/{owner.name}"]

    if owner.kind == "ReplicaSet":
        replica_set = call_api(
            f"ReplicaSet {namespace}/{owner.name}",
            lambda: clients.apps.read_namespaced_replica_set(
                owner.name, namespace, _request_timeout=timeout
            ),
        )
        if isinstance(replica_set, ToolError):
            return replica_set
        rs_owner = controller_reference(replica_set.metadata)
        if rs_owner is None or rs_owner.kind != "Deployment":
            if rs_owner is not None:
                chain.append(f"{rs_owner.kind}/{rs_owner.name}")
            return OwnerWorkload(
                namespace=namespace, pod=name, owner_chain=chain, replica_set=owner.name
            )
        chain.append(f"Deployment/{rs_owner.name}")
        deployment = call_api(
            f"Deployment {namespace}/{rs_owner.name}",
            lambda: clients.apps.read_namespaced_deployment(
                rs_owner.name, namespace, _request_timeout=timeout
            ),
        )
        if isinstance(deployment, ToolError):
            return deployment
        return OwnerWorkload(
            namespace=namespace,
            pod=name,
            owner_chain=chain,
            replica_set=owner.name,
            workload=_deployment_summary(deployment),
        )

    if owner.kind == "StatefulSet":
        stateful_set = call_api(
            f"StatefulSet {namespace}/{owner.name}",
            lambda: clients.apps.read_namespaced_stateful_set(
                owner.name, namespace, _request_timeout=timeout
            ),
        )
        if isinstance(stateful_set, ToolError):
            return stateful_set
        return OwnerWorkload(
            namespace=namespace,
            pod=name,
            owner_chain=chain,
            workload=_stateful_set_summary(stateful_set),
        )

    if owner.kind == "DaemonSet":
        daemon_set = call_api(
            f"DaemonSet {namespace}/{owner.name}",
            lambda: clients.apps.read_namespaced_daemon_set(
                owner.name, namespace, _request_timeout=timeout
            ),
        )
        if isinstance(daemon_set, ToolError):
            return daemon_set
        return OwnerWorkload(
            namespace=namespace,
            pod=name,
            owner_chain=chain,
            workload=_daemon_set_summary(daemon_set),
        )

    # Other controllers, such as Jobs, are reported by kind and name only.
    return OwnerWorkload(
        namespace=namespace,
        pod=name,
        owner_chain=chain,
        workload=WorkloadSummary(kind=owner.kind, name=owner.name),
    )


@guarded
def get_rollout_history(
    clients: K8sClients,
    namespace: str,
    deployment: str,
    *,
    limit: int = DEFAULT_ROLLOUT_LIMIT,
    timeout: float | None = None,
) -> RolloutHistory | ToolError:
    """Return the most recent ReplicaSets of a Deployment, newest revision first.

    Each revision lists its images, creation time, and change cause, so that a failure can
    be matched with a recent rollout.
    """
    timeout = timeout or clients.timeout
    owner = call_api(
        f"Deployment {namespace}/{deployment}",
        lambda: clients.apps.read_namespaced_deployment(
            deployment, namespace, _request_timeout=timeout
        ),
    )
    if isinstance(owner, ToolError):
        return owner
    if owner.metadata is None or owner.metadata.uid is None:
        return ToolError(
            error=ErrorKind.API_ERROR,
            message=f"Deployment {namespace}/{deployment} has no UID.",
        )
    uid = owner.metadata.uid
    labels = owner.spec.selector.match_labels if owner.spec and owner.spec.selector else None
    selector = ",".join(f"{key}={value}" for key, value in sorted((labels or {}).items()))

    response = call_api(
        f"ReplicaSets of Deployment {namespace}/{deployment}",
        lambda: clients.apps.list_namespaced_replica_set(
            namespace, label_selector=selector or None, _request_timeout=timeout
        ),
    )
    if isinstance(response, ToolError):
        return response

    current = _revision(owner.metadata)
    owned: list[V1ReplicaSet] = [
        rs
        for rs in response.items
        if any(
            ref.uid == uid
            for ref in ((rs.metadata.owner_references if rs.metadata else None) or [])
        )
    ]
    revisions = [_rollout_revision(rs, current) for rs in owned]
    revisions.sort(key=lambda r: (r.revision or 0, r.created_at is not None), reverse=True)
    return RolloutHistory(
        namespace=namespace,
        deployment=deployment,
        current_revision=current,
        revisions=revisions[:limit],
    )


def _rollout_revision(replica_set: V1ReplicaSet, current: int | None) -> RolloutRevision:
    metadata = replica_set.metadata
    revision = _revision(metadata)
    annotations = (metadata.annotations if metadata else None) or {}
    return RolloutRevision(
        revision=revision,
        replica_set=(metadata.name if metadata else None) or "",
        current=revision is not None and revision == current,
        images=template_images(replica_set.spec.template if replica_set.spec else None),
        created_at=metadata.creation_timestamp if metadata else None,
        change_cause=annotations.get(CHANGE_CAUSE_ANNOTATION),
        desired_replicas=replica_set.spec.replicas if replica_set.spec else None,
        ready_replicas=(replica_set.status.ready_replicas or 0) if replica_set.status else None,
    )
