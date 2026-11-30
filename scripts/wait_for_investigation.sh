#!/bin/sh
# Wait until the agent in the kind cluster logs a completed investigation of an alert, and
# fail when the timeout passes first.
# Usage: scripts/wait_for_investigation.sh ALERT_NAME [TIMEOUT_SECONDS]
set -eu

. "$(dirname "$0")/lib.sh"

POLL_SECONDS=10

alert="${1:-}"
timeout="${2:-600}"
if [ -z "$alert" ]
then
    echo "Usage: $0 ALERT_NAME [TIMEOUT_SECONDS]" >&2
    exit 2
fi

require_cluster
echo "Waiting up to ${timeout} seconds for a completed investigation of ${alert}."
deadline=$(($(date +%s) + timeout))
while [ "$(date +%s)" -lt "$deadline" ]
do
    # Each log line is one JSON object. The line of a completed investigation carries the
    # message and the alert name.
    line=$(kubectl --context "$KUBE_CONTEXT" --namespace "$AGENT_NAMESPACE" \
        logs "deployment/${AGENT_RELEASE}" 2>/dev/null \
        | grep '"message": "Investigation completed"' \
        | grep "\"alert_name\": \"${alert}\"" \
        | head -n 1)
    if [ -n "$line" ]
    then
        echo "The agent completed an investigation of ${alert}:"
        echo "$line"
        exit 0
    fi
    sleep "$POLL_SECONDS"
done

echo "The agent did not complete an investigation of ${alert} within ${timeout} seconds." >&2
exit 1
