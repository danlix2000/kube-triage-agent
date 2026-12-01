#!/bin/sh
# List, apply, and reset the failure scenarios in scenarios/.
set -eu

. "$(dirname "$0")/lib.sh"

expected_field() {
    sed -n "s/^$2: *//p" "scenarios/$1/expected.yaml"
}

list_scenarios() {
    printf '%-20s %-33s %s\n' "NAME" "EXPECTED ALERT" "ROOT CAUSE CATEGORY"
    for dir in scenarios/*/
    do
        name=$(basename "$dir")
        printf '%-20s %-33s %s\n' "$name" "$(expected_field "$name" alert)" \
            "$(expected_field "$name" root_cause_category)"
    done
    echo
    echo "Apply a scenario with: make scenario NAME=<name>"
}

apply_scenario() {
    name="$1"
    case "$name" in
        "" | */* | .*)
            echo "Set NAME to one of the scenarios below." >&2
            list_scenarios >&2
            exit 2
            ;;
    esac
    if [ ! -f "scenarios/${name}/manifest.yaml" ]
    then
        echo "Unknown scenario: ${name}" >&2
        list_scenarios >&2
        exit 2
    fi

    require_cluster
    # An autoscaler reads CPU usage from the metrics API, which metrics-server provides.
    if grep -q '^kind: HorizontalPodAutoscaler$' "scenarios/${name}/manifest.yaml" \
        && ! kubectl --context "$KUBE_CONTEXT" get apiservice v1beta1.metrics.k8s.io >/dev/null 2>&1
    then
        echo "The ${name} scenario needs metrics-server. Run make metrics-server first." >&2
        exit 1
    fi
    kubectl --context "$KUBE_CONTEXT" create namespace "$DEMO_NAMESPACE" --dry-run=client --output yaml \
        | kubectl --context "$KUBE_CONTEXT" apply -f -
    kubectl --context "$KUBE_CONTEXT" apply -f "scenarios/${name}/manifest.yaml"
    echo "Applied the ${name} scenario. Expect the $(expected_field "$name" alert) alert in Alertmanager."
}

reset_scenarios() {
    require_cluster
    kubectl --context "$KUBE_CONTEXT" delete namespace "$DEMO_NAMESPACE" --ignore-not-found --wait=true
}

case "${1:-}" in
    list)
        list_scenarios
        ;;
    apply)
        apply_scenario "${2:-}"
        ;;
    reset)
        reset_scenarios
        ;;
    *)
        echo "Usage: $0 list | apply NAME | reset" >&2
        exit 2
        ;;
esac
