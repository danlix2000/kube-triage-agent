# Shared settings and helpers for the local environment scripts.
# Source this file from another script instead of running it directly.

CLUSTER_NAME="kube-triage"
KUBE_CONTEXT="kind-${CLUSTER_NAME}"
MONITORING_NAMESPACE="monitoring"
MONITORING_RELEASE="kube-prometheus-stack"
DEMO_NAMESPACE="demo"

# Run from the repository root so that relative paths resolve.
cd "$(dirname "$0")/.."

cluster_exists() {
    kind get clusters 2>/dev/null | grep -qx "$CLUSTER_NAME"
}

require_cluster() {
    if ! cluster_exists
    then
        echo "The kind cluster ${CLUSTER_NAME} does not exist. Run make cluster first." >&2
        exit 1
    fi
}
