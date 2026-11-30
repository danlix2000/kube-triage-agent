#!/bin/sh
# Install kube-prometheus-stack and the demo alert rules into the kind cluster.
# MONITORING_VALUES names an extra values file that overrides deploy/monitoring/values.yaml,
# for example deploy/monitoring/e2e-values.yaml.
set -eu

. "$(dirname "$0")/lib.sh"

require_cluster
install_monitoring "$KUBE_CONTEXT" "${MONITORING_VALUES:-}"
echo "Monitoring is ready. Run make prometheus, make alertmanager, or make grafana to open a UI."
