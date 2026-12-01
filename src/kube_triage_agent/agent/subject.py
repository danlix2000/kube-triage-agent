"""The alert families and the object that an alert is about.

An alert is about a pod, a namespace, or another object that one of its labels names, such
as a Job or a node. The evidence plan, the report, and the notifiers use the same object.
"""

from collections.abc import Mapping
from dataclasses import dataclass

# Each family holds the alert of the triage rules of this project and the matching alert of
# the kube-prometheus-stack, so that both get the same evidence. Any other alert with a
# namespace and a pod label gets the generic pod and workload investigation, unless its
# labels name another object, as find_subject describes.
CRASH_LOOP_ALERTS = frozenset({"ContainerCrashLooping", "KubePodCrashLooping"})
WAITING_ALERTS = frozenset({"ContainerImagePullFailing", "KubeContainerWaiting"})
MEMORY_ALERTS = frozenset({"ContainerOOMKilled"})
NOT_READY_ALERTS = frozenset({"PodNotReady", "KubePodNotReady"})
ROLLOUT_ALERTS = CRASH_LOOP_ALERTS | WAITING_ALERTS
KNOWN_ALERTS = ROLLOUT_ALERTS | MEMORY_ALERTS | NOT_READY_ALERTS

# Alerts about objects other than pods: the triage rules of this project for each kind of
# object, followed by the standard alerts of the kube-prometheus-stack about it.
JOB_ALERTS = frozenset({"JobFailed", "KubeJobFailed", "KubeJobNotCompleted"})
AUTOSCALER_ALERTS = frozenset(
    {"HorizontalPodAutoscalerMaxedOut", "KubeHpaMaxedOut", "KubeHpaReplicasMismatch"}
)
VOLUME_ALERTS = frozenset(
    {
        "PersistentVolumeClaimPending",
        "KubePersistentVolumeFillingUp",
        "KubePersistentVolumeInodesFillingUp",
    }
)
SERVICE_ALERTS = frozenset({"ServiceWithoutReadyEndpoints"})
DEPLOYMENT_ALERTS = frozenset(
    {
        "KubeDeploymentReplicasMismatch",
        "KubeDeploymentRolloutStuck",
        "KubeDeploymentGenerationMismatch",
    }
)
STATEFUL_SET_ALERTS = frozenset(
    {
        "KubeStatefulSetReplicasMismatch",
        "KubeStatefulSetGenerationMismatch",
        "KubeStatefulSetUpdateNotRolledOut",
    }
)
NODE_ALERTS = frozenset(
    {
        "NodeNotReady",
        "NodeUnderPressure",
        "KubeNodeNotReady",
        "KubeNodeUnreachable",
        "KubeNodePressure",
        "KubeNodeEviction",
        "KubeNodeReadinessFlapping",
        "KubeletTooManyPods",
    }
)

NODE_LABEL = "node"
# The labels that kube-state-metrics and the kubelet use to name an object, with the kind
# of the object and its alerts. An alert with one of these labels and no pod label is about
# that object. So is a known alert about the object even with a pod label, because an
# alert on a kube-state-metrics series that is not about a pod carries the pod and
# container labels of the kube-state-metrics pod that exports the series, unless the rule
# aggregates them away. The service label comes last, because it also names the Service
# through which Prometheus scrapes a target.
SUBJECT_LABELS: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("job_name", "Job", JOB_ALERTS),
    ("cronjob", "CronJob", frozenset()),
    ("horizontalpodautoscaler", "HorizontalPodAutoscaler", AUTOSCALER_ALERTS),
    ("persistentvolumeclaim", "PersistentVolumeClaim", VOLUME_ALERTS),
    ("deployment", "Deployment", DEPLOYMENT_ALERTS),
    ("statefulset", "StatefulSet", STATEFUL_SET_ALERTS),
    ("service", "Service", SERVICE_ALERTS),
)
# Every alert that has an evidence plan of its own, for pods and for other objects.
PLANNED_ALERTS = (
    KNOWN_ALERTS | NODE_ALERTS | frozenset().union(*(alerts for _, _, alerts in SUBJECT_LABELS))
)


@dataclass(frozen=True)
class AlertSubject:
    """The object that an alert is about when it is not a pod. A node has no namespace."""

    kind: str
    name: str
    namespace: str | None = None

    def describe(self) -> str:
        """Name the object, such as Job demo/backup or Node worker-1."""
        if self.namespace:
            return f"{self.kind} {self.namespace}/{self.name}"
        return f"{self.kind} {self.name}"


def find_subject(
    alert_name: str, namespace: str | None, pod: str | None, labels: Mapping[str, str]
) -> AlertSubject | None:
    """Return the object that an alert is about, or None for a pod or namespace alert."""
    node = labels.get(NODE_LABEL)
    if node and alert_name in NODE_ALERTS:
        return AlertSubject("Node", node)
    if alert_name in KNOWN_ALERTS:
        return None
    if namespace:
        for label, kind, alerts in SUBJECT_LABELS:
            name = labels.get(label)
            if name and (pod is None or alert_name in alerts):
                return AlertSubject(kind, name, namespace)
    if node and pod is None:
        return AlertSubject("Node", node)
    return None
