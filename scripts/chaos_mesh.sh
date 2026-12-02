#!/bin/sh
# Install Chaos Mesh into the kind cluster for the chaos scenarios, or remove it again with
# its experiments and custom resource definitions.
set -eu

. "$(dirname "$0")/lib.sh"

# Fail when a protected namespace allows Chaos Mesh to inject faults into its pods.
check_protected_namespaces() {
    unsafe=""
    for namespace in $CHAOS_PROTECTED_NAMESPACES
    do
        value=$(kubectl --context "$KUBE_CONTEXT" get namespace "$namespace" --ignore-not-found \
            --output "jsonpath={.metadata.annotations.chaos-mesh\.org/inject}")
        if [ "$value" = "enabled" ]
        then
            unsafe="${unsafe} ${namespace}"
        fi
    done
    if [ -n "$unsafe" ]
    then
        echo "These namespaces have the annotation ${CHAOS_INJECT_ANNOTATION}=enabled, so Chaos Mesh could inject faults into them:${unsafe}" >&2
        echo "Remove it with: kubectl --context ${KUBE_CONTEXT} annotate namespace NAME ${CHAOS_INJECT_ANNOTATION}-" >&2
        exit 1
    fi
}

# Print the resource names of the Chaos Mesh custom resource definitions, such as
# podchaos.chaos-mesh.org, with workflows and schedules first, because they create other
# experiments.
chaos_resources() {
    all=$(kubectl --context "$KUBE_CONTEXT" get customresourcedefinitions --output name \
        | sed -n 's|^customresourcedefinition\.apiextensions\.k8s\.io/\(.*\.chaos-mesh\.org\)$|\1|p')
    for first in workflows.chaos-mesh.org schedules.chaos-mesh.org
    do
        if echo "$all" | grep -qx "$first"
        then
            echo "$first"
        fi
    done
    echo "$all" | grep -vx -e workflows.chaos-mesh.org -e schedules.chaos-mesh.org || true
}

install_chaos_mesh() {
    require_cluster
    check_protected_namespaces
    echo "Installing Chaos Mesh chart ${CHAOS_MESH_CHART_VERSION} into the ${CHAOS_MESH_NAMESPACE} namespace."
    helm upgrade --install "$CHAOS_MESH_RELEASE" chaos-mesh \
        --repo "$CHAOS_MESH_CHART_REPO" \
        --version "$CHAOS_MESH_CHART_VERSION" \
        --kube-context "$KUBE_CONTEXT" \
        --namespace "$CHAOS_MESH_NAMESPACE" \
        --create-namespace \
        --values deploy/chaos-mesh/values.yaml \
        --wait \
        --timeout 10m
    kubectl --context "$KUBE_CONTEXT" --namespace "$CHAOS_MESH_NAMESPACE" get pods
    echo "Chaos Mesh is ready. It injects faults only into namespaces with the annotation ${CHAOS_INJECT_ANNOTATION}=enabled."
    echo "Run the chaos scenarios with, for example: make eval ARGS=\"--model fake --scenario backend-partition\""
}

uninstall_chaos_mesh() {
    require_cluster
    resources=$(chaos_resources)
    # Deleting the experiments while the controller still runs lets it remove the faults
    # that it injected, such as the network rules of a NetworkChaos.
    for resource in $resources
    do
        kubectl --context "$KUBE_CONTEXT" delete "$resource" --all --all-namespaces \
            --ignore-not-found --wait=true --timeout=5m
    done
    echo "Removing the Chaos Mesh release from the ${CHAOS_MESH_NAMESPACE} namespace."
    helm uninstall "$CHAOS_MESH_RELEASE" \
        --kube-context "$KUBE_CONTEXT" \
        --namespace "$CHAOS_MESH_NAMESPACE" \
        --ignore-not-found \
        --wait \
        --timeout 5m
    # Helm keeps the custom resource definitions of a chart, so they are deleted here.
    for resource in $resources
    do
        kubectl --context "$KUBE_CONTEXT" delete customresourcedefinition "$resource" --ignore-not-found
    done
    kubectl --context "$KUBE_CONTEXT" delete namespace "$CHAOS_MESH_NAMESPACE" --ignore-not-found --wait=true
    echo "Chaos Mesh is removed."
}

case "${1:-}" in
    install)
        install_chaos_mesh
        ;;
    uninstall)
        uninstall_chaos_mesh
        ;;
    *)
        echo "Usage: $0 install | uninstall" >&2
        exit 2
        ;;
esac
