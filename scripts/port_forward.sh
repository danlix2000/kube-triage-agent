#!/bin/sh
# Forward a local port to Prometheus, Alertmanager, or Grafana in the kind cluster.
set -eu

. "$(dirname "$0")/lib.sh"

component="${1:-}"
case "$component" in
    prometheus)
        service="${MONITORING_RELEASE}-prometheus"
        local_port=9090
        remote_port=9090
        ;;
    alertmanager)
        service="${MONITORING_RELEASE}-alertmanager"
        local_port=9093
        remote_port=9093
        ;;
    grafana)
        service="${MONITORING_RELEASE}-grafana"
        local_port=3000
        remote_port=80
        ;;
    *)
        echo "Usage: $0 prometheus|alertmanager|grafana" >&2
        exit 2
        ;;
esac

require_cluster

echo "Open http://localhost:${local_port} to reach ${component}. Press Ctrl+C to stop."
if [ "$component" = "grafana" ]
then
    login=$(kubectl --context "$KUBE_CONTEXT" --namespace "$MONITORING_NAMESPACE" \
        get secret "$service" \
        --output go-template='user {{index .data "admin-user" | base64decode}}, password {{index .data "admin-password" | base64decode}}')
    echo "Grafana login: ${login}"
fi

exec kubectl --context "$KUBE_CONTEXT" --namespace "$MONITORING_NAMESPACE" \
    port-forward "service/${service}" "${local_port}:${remote_port}"
