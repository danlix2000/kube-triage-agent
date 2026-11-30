#!/bin/sh
# Delete the kind cluster.
set -eu

. "$(dirname "$0")/lib.sh"

if cluster_exists
then
    kind delete cluster --name "$CLUSTER_NAME"
else
    echo "The kind cluster ${CLUSTER_NAME} does not exist."
fi
