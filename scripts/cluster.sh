#!/bin/sh
# Create the kind cluster unless it already exists.
set -eu

. "$(dirname "$0")/lib.sh"

if cluster_exists
then
    echo "The kind cluster ${CLUSTER_NAME} already exists."
else
    kind create cluster --config deploy/kind/cluster.yaml
fi

kubectl --context "$KUBE_CONTEXT" wait node --all --for=condition=Ready --timeout=3m
kubectl --context "$KUBE_CONTEXT" get nodes
