# Shared settings and helpers for the local environment scripts.
# Source this file from another script instead of running it directly.

CLUSTER_NAME="kube-triage"
KUBE_CONTEXT="kind-${CLUSTER_NAME}"
MONITORING_NAMESPACE="monitoring"
MONITORING_RELEASE="kube-prometheus-stack"
MONITORING_CHART="oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack"
MONITORING_CHART_VERSION="94.2.1"
DEMO_NAMESPACE="demo"
METRICS_SERVER_CHART_REPO="https://kubernetes-sigs.github.io/metrics-server/"
METRICS_SERVER_CHART_VERSION="3.14.0"
CHAOS_MESH_NAMESPACE="chaos-mesh"
CHAOS_MESH_RELEASE="chaos-mesh"
CHAOS_MESH_CHART_REPO="https://charts.chaos-mesh.org"
CHAOS_MESH_CHART_VERSION="2.8.9"
# Chaos Mesh injects faults only into namespaces with this annotation set to enabled.
CHAOS_INJECT_ANNOTATION="chaos-mesh.org/inject"
# Namespaces that must never carry the annotation.
CHAOS_PROTECTED_NAMESPACES="kube-system monitoring kube-triage chaos-mesh"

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

AGENT_NAMESPACE="kube-triage"
AGENT_RELEASE="kube-triage-agent"
AGENT_CHART="deploy/helm/kube-triage-agent"
AGENT_IMAGE="${AGENT_IMAGE:-kube-triage-agent:dev}"
OLLAMA_PORT=11434

# Print the IPv4 gateway of the kind Docker network, which is the address of the host as
# seen from the cluster nodes on Linux. Print nothing when the network does not exist.
kind_gateway() {
    docker network inspect kind \
        --format '{{range .IPAM.Config}}{{println .Gateway}}{{end}}' 2>/dev/null \
        | grep -E '^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$' | head -n 1
}

# Succeed when Docker runs in Docker Desktop, where containers reach the host through
# host.docker.internal.
is_docker_desktop() {
    docker info --format '{{.OperatingSystem}}' 2>/dev/null | grep -q "Docker Desktop"
}

# Succeed when an Ollama API answers at the given base URL.
ollama_answers() {
    command -v curl >/dev/null 2>&1 \
        && curl --silent --max-time 3 --output /dev/null "$1/api/version"
}

# install_monitoring CONTEXT [VALUES_FILE]: install kube-prometheus-stack and the demo alert
# rules into the cluster of a kubeconfig context, and wait until Prometheus and
# Alertmanager are available. The optional values file overrides deploy/monitoring/values.yaml.
install_monitoring() {
    monitoring_context="$1"
    monitoring_values="${2:-}"
    set -- --values deploy/monitoring/values.yaml
    if [ -n "$monitoring_values" ]
    then
        set -- "$@" --values "$monitoring_values"
    fi

    echo "Installing kube-prometheus-stack ${MONITORING_CHART_VERSION} into the ${MONITORING_NAMESPACE} namespace."
    helm upgrade --install "$MONITORING_RELEASE" "$MONITORING_CHART" \
        --version "$MONITORING_CHART_VERSION" \
        --kube-context "$monitoring_context" \
        --namespace "$MONITORING_NAMESPACE" \
        --create-namespace \
        "$@" \
        --wait \
        --timeout 10m

    echo "Applying the demo alert rules."
    kubectl --context "$monitoring_context" apply -f deploy/monitoring/alert-rules.yaml

    echo "Waiting for Prometheus and Alertmanager to become available."
    kubectl --context "$monitoring_context" --namespace "$MONITORING_NAMESPACE" \
        wait prometheus,alertmanager --all --for=condition=Available --timeout=5m

    kubectl --context "$monitoring_context" --namespace "$MONITORING_NAMESPACE" get pods
}
