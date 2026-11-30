#!/bin/sh
# Lint the Helm chart and validate the manifests that it renders with kubeconform. Each
# value set is checked against the oldest Kubernetes version that the chart supports and
# against the version of the kind cluster. The check downloads JSON schemas but never
# contacts a cluster.
set -eu

. "$(dirname "$0")/lib.sh"

KUBERNETES_VERSIONS="1.29.0 1.37.0"
# Resource types of the Prometheus Operator that the chart can create.
OPERATOR_APIS="monitoring.coreos.com/v1/ServiceMonitor monitoring.coreos.com/v1/PrometheusRule monitoring.coreos.com/v1alpha1/AlertmanagerConfig"
# Schemas of custom resources such as the ServiceMonitor, pinned to a commit of the
# CRDs catalog so that the result does not change between runs.
CRD_SCHEMAS="https://raw.githubusercontent.com/datreeio/CRDs-catalog/b50f3fbc45169a14b6d2d3f767b32fd96ef4a3fa/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json"

for tool in helm kubeconform
do
    if ! command -v "$tool" >/dev/null 2>&1
    then
        echo "${tool} is not installed. docs/development.md lists the tools that make chart-check needs." >&2
        exit 1
    fi
done

# kubeconform reads only files named with a .yaml, .yml, or .json extension.
workdir=$(mktemp -d)
trap 'rm -rf "$workdir"' EXIT
rendered="${workdir}/manifests.yaml"

# check NAME OPERATOR HELM_ARGS...: lint and render the chart with the arguments, and
# validate the rendered manifests. OPERATOR is yes when the cluster has the resource types
# of the Prometheus Operator, and no otherwise.
check() {
    name="$1"
    api_versions=""
    if [ "$2" = yes ]
    then
        for api in $OPERATOR_APIS
        do
            api_versions="${api_versions} --api-versions=${api}"
        done
    fi
    shift 2
    for version in $KUBERNETES_VERSIONS
    do
        echo "Checking ${name} against Kubernetes ${version}."
        helm lint --strict --quiet "$AGENT_CHART" --kube-version "$version" "$@"
        helm template "$AGENT_RELEASE" "$AGENT_CHART" \
            --namespace "$AGENT_NAMESPACE" \
            --kube-version "$version" \
            $api_versions \
            "$@" >"$rendered"
        kubeconform -strict -summary \
            -kubernetes-version "$version" \
            -schema-location default \
            -schema-location "$CRD_SCHEMAS" \
            "$rendered"
    done
}

check "the default values" yes

check "the kind values" yes \
    --values deploy/kind/agent-values.yaml \
    --set-string image.tag=dev

check "the values without the Prometheus Operator" no \
    --set serviceMonitor.enabled=false

check "the values with every optional resource" yes \
    --set rbac.readConfigMaps=true \
    --set networkPolicy.enabled=true \
    --set networkPolicy.egress.enabled=true \
    --set-json 'networkPolicy.egress.rules=[{"to":[{"ipBlock":{"cidr":"10.0.0.0/8"}}],"ports":[{"port":443,"protocol":"TCP"}]}]' \
    --set-string existingSecret=kube-triage-agent \
    --set-json 'extraEnv=[{"name":"KUBE_TRIAGE_DEDUP_COOLDOWN_MINUTES","value":"60"}]' \
    --set-json 'imagePullSecrets=[{"name":"registry"}]' \
    --set-string 'serviceAccount.annotations.example\.com/role=triage' \
    --set prometheusRule.enabled=true \
    --set alertmanagerConfig.enabled=true \
    --set-string alertmanagerConfig.bearerTokenSecret.name=kube-triage-webhook

check "the AWS values" yes \
    --values "${AGENT_CHART}/values-aws.yaml"

check "the example values for an existing cluster" yes \
    --values examples/values-existing-cluster.yaml

echo "The chart passed every check."
