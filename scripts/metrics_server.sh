#!/bin/sh
# Install metrics-server into the kind cluster, which the hpa-maxed scenario needs.
set -eu

. "$(dirname "$0")/lib.sh"

require_cluster
echo "Installing metrics-server chart ${METRICS_SERVER_CHART_VERSION} into the kube-system namespace."
helm upgrade --install metrics-server metrics-server \
    --repo "$METRICS_SERVER_CHART_REPO" \
    --version "$METRICS_SERVER_CHART_VERSION" \
    --kube-context "$KUBE_CONTEXT" \
    --namespace kube-system \
    --values deploy/monitoring/metrics-server-values.yaml \
    --wait \
    --timeout 5m

echo "Waiting for the metrics API."
kubectl --context "$KUBE_CONTEXT" wait apiservice v1beta1.metrics.k8s.io \
    --for=condition=Available --timeout=3m
echo "metrics-server is ready. Apply the hpa-maxed scenario with make scenario NAME=hpa-maxed."
