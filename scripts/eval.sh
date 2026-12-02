#!/bin/sh
# Run the evaluation harness on the kind cluster. Every argument goes to kube-triage eval,
# for example: sh scripts/eval.sh --model fake --scenario crashloop
set -eu

. "$(dirname "$0")/lib.sh"

require_cluster
exec uv run --locked kube-triage eval --context "$KUBE_CONTEXT" "$@"
