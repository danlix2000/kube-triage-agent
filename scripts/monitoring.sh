#!/bin/sh
# Install kube-prometheus-stack and the demo alert rules into the kind cluster.
set -eu

. "$(dirname "$0")/lib.sh"

CHART="oci://ghcr.io/prometheus-community/charts/kube-prometheus-stack"
CHART_VERSION="94.2.1"

require_cluster

# MONITORING_VALUES names an extra values file that overrides values.yaml, for example
# deploy/monitoring/e2e-values.yaml.
set -- --values deploy/monitoring/values.yaml
if [ -n "${MONITORING_VALUES:-}" ]
then
    set -- "$@" --values "$MONITORING_VALUES"
fi

echo "Installing kube-prometheus-stack ${CHART_VERSION} into the ${MONITORING_NAMESPACE} namespace."
helm upgrade --install "$MONITORING_RELEASE" "$CHART" \
    --version "$CHART_VERSION" \
    --kube-context "$KUBE_CONTEXT" \
    --namespace "$MONITORING_NAMESPACE" \
    --create-namespace \
    "$@" \
    --wait \
    --timeout 10m

echo "Applying the demo alert rules."
kubectl --context "$KUBE_CONTEXT" apply -f deploy/monitoring/alert-rules.yaml

echo "Waiting for Prometheus and Alertmanager to become available."
kubectl --context "$KUBE_CONTEXT" --namespace "$MONITORING_NAMESPACE" \
    wait prometheus,alertmanager --all --for=condition=Available --timeout=5m

kubectl --context "$KUBE_CONTEXT" --namespace "$MONITORING_NAMESPACE" get pods
echo "Monitoring is ready. Run make prometheus, make alertmanager, or make grafana to open a UI."
