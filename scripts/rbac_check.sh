#!/bin/sh
# Prove with kubectl auth can-i, impersonating the service account of the agent, that the
# agent can read what its evidence tools need, and that it can neither read Secrets nor
# create, change, or delete any resource.
set -eu

. "$(dirname "$0")/lib.sh"

SUBJECT="system:serviceaccount:${AGENT_NAMESPACE}:${AGENT_RELEASE}"
READ_VERBS="get list watch"
WRITE_VERBS="create update patch delete deletecollection"
failures=0

require_cluster
if ! kubectl --context "$KUBE_CONTEXT" --namespace "$AGENT_NAMESPACE" \
    get serviceaccount "$AGENT_RELEASE" >/dev/null 2>&1
then
    echo "The service account ${AGENT_NAMESPACE}/${AGENT_RELEASE} does not exist. Run make deploy first." >&2
    exit 1
fi

# expect yes|no ARGS: run kubectl auth can-i ARGS as the agent and compare the answer.
expect() {
    expected="$1"
    shift
    if kubectl --context "$KUBE_CONTEXT" auth can-i "$@" --as "$SUBJECT" --quiet 2>/dev/null
    then
        actual=yes
    else
        actual=no
    fi
    if [ "$actual" = "$expected" ]
    then
        printf '  ok    %-3s  %s\n' "$actual" "$*"
    else
        printf '  FAIL  %-3s  %s, expected %s\n' "$actual" "$*" "$expected"
        failures=$((failures + 1))
    fi
}

echo "Checking the permissions of ${SUBJECT}."
echo
echo "Reads that the evidence tools need:"
for verb in $READ_VERBS
do
    for resource in pods events nodes persistentvolumeclaims services \
        replicasets.apps deployments.apps statefulsets.apps daemonsets.apps \
        jobs.batch cronjobs.batch horizontalpodautoscalers.autoscaling \
        endpointslices.discovery.k8s.io storageclasses.storage.k8s.io
    do
        expect yes "$verb" "$resource" --all-namespaces
    done
    expect yes "$verb" pods --subresource=log --all-namespaces
done

echo
echo "Secrets and ConfigMaps, in every namespace and in the namespace of the agent:"
for verb in $READ_VERBS
do
    for resource in secrets configmaps
    do
        expect no "$verb" "$resource" --all-namespaces
        expect no "$verb" "$resource" --namespace "$AGENT_NAMESPACE"
    done
done

echo
echo "Changes to resources:"
for verb in $WRITE_VERBS
do
    for resource in pods events nodes namespaces services configmaps secrets \
        serviceaccounts persistentvolumeclaims replicasets.apps deployments.apps \
        statefulsets.apps daemonsets.apps jobs.batch cronjobs.batch \
        horizontalpodautoscalers.autoscaling endpointslices.discovery.k8s.io \
        storageclasses.storage.k8s.io \
        roles.rbac.authorization.k8s.io rolebindings.rbac.authorization.k8s.io \
        clusterroles.rbac.authorization.k8s.io clusterrolebindings.rbac.authorization.k8s.io \
        '*'
    do
        expect no "$verb" "$resource" --all-namespaces
    done
done

echo
echo "Exec, attach, port forwarding, eviction, impersonation, and escalation:"
for subresource in exec attach portforward eviction
do
    expect no create pods --subresource="$subresource" --all-namespaces
done
for resource in users groups serviceaccounts
do
    expect no impersonate "$resource" --all-namespaces
done
expect no escalate clusterroles.rbac.authorization.k8s.io
expect no bind clusterroles.rbac.authorization.k8s.io
expect no '*' '*' --all-namespaces

# The spot checks above cannot cover every resource type, so the complete list of rules
# is checked as well. Every authenticated user may create self reviews, which ask the API
# server about the own permissions and change nothing, so those rules are allowed.
echo
echo "Every rule of the service account, in the namespace of the agent:"
unexpected=$(kubectl --context "$KUBE_CONTEXT" --namespace "$AGENT_NAMESPACE" \
    auth can-i --list --as "$SUBJECT" | awk '
    NR > 1 {
        match($0, /\[[^]]*\]$/)
        verbs = substr($0, RSTART + 1, RLENGTH - 2)
        count = split(verbs, list, " ")
        for (i = 1; i <= count; i++) {
            verb = list[i]
            if (verb == "get" || verb == "list" || verb == "watch") continue
            if (verb == "create" && $1 ~ /^selfsubject(access|rules)?reviews\./) continue
            print "  " $1 " " verb
        }
    }')
if [ -n "$unexpected" ]
then
    echo "  FAIL  rules that allow more than reading:"
    echo "$unexpected"
    failures=$((failures + 1))
else
    echo "  ok    only get, list, and watch, apart from self reviews"
fi

echo
if [ "$failures" -gt 0 ]
then
    echo "${failures} check(s) failed." >&2
    exit 1
fi
echo "All checks passed. The agent can read its evidence, cannot read Secrets, and cannot change any resource."
