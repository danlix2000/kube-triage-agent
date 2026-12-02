#!/bin/sh
# List, apply, and reset the failure scenarios in scenarios/.
set -eu

. "$(dirname "$0")/lib.sh"

# expected_field DIR FIELD: print one field of the expected.yaml in the directory.
expected_field() {
    sed -n "s/^$2: *//p" "$1/expected.yaml"
}

# list_dirs PATTERN: print one row for each scenario directory that matches the pattern.
list_dirs() {
    for dir in $1
    do
        if [ -f "${dir}expected.yaml" ]
        then
            printf '%-20s %-33s %s\n' "$(basename "$dir")" "$(expected_field "$dir" alert)" \
                "$(expected_field "$dir" root_cause_category)"
        fi
    done
}

list_scenarios() {
    printf '%-20s %-33s %s\n' "NAME" "EXPECTED ALERT" "ROOT CAUSE CATEGORY"
    list_dirs "scenarios/*/"
    echo
    echo "Apply a scenario with: make scenario NAME=<name>"
    echo
    echo "Chaos scenarios, which break the demo app in scenarios/chaos while it runs:"
    printf '%-20s %-33s %s\n' "NAME" "EXPECTED ALERT" "ROOT CAUSE CATEGORY"
    list_dirs "scenarios/chaos/*/"
    echo
    echo "Install Chaos Mesh with make chaos-install, then evaluate a chaos scenario with:"
    echo "make eval ARGS=\"--model fake --scenario <name>\""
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
    echo "Applied the ${name} scenario. Expect the $(expected_field "scenarios/${name}" alert) alert in Alertmanager."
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
