#!/bin/sh
# Build, load, deploy, follow, and remove the agent in the local kind cluster.
set -eu

. "$(dirname "$0")/lib.sh"

# AGENT_PLATFORM builds for another platform than the local machine, for example
# linux/amd64 for the EKS nodes.
build_image() {
    version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -n 1)
    revision=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
    created=$(date -u +%Y-%m-%dT%H:%M:%SZ)
    echo "Building ${AGENT_IMAGE} for version ${version} at revision ${revision}."
    docker build \
        ${AGENT_PLATFORM:+--platform "$AGENT_PLATFORM"} \
        --tag "$AGENT_IMAGE" \
        --build-arg "VERSION=${version}" \
        --build-arg "REVISION=${revision}" \
        --build-arg "CREATED=${created}" \
        .
}

load_image() {
    require_cluster
    kind load docker-image "$AGENT_IMAGE" --name "$CLUSTER_NAME"
}

# Print the URL at which the agent pod reaches Ollama on the host. OLLAMA_URL overrides it.
ollama_url() {
    if [ -n "${OLLAMA_URL:-}" ]
    then
        echo "$OLLAMA_URL"
    elif is_docker_desktop
    then
        echo "http://host.docker.internal:${OLLAMA_PORT}"
    else
        echo "http://$(kind_gateway):${OLLAMA_PORT}"
    fi
}

deploy() {
    require_cluster
    provider="${LLM_PROVIDER:-ollama}"
    set -- \
        --values deploy/kind/agent-values.yaml \
        --set-string "image.repository=${AGENT_IMAGE%:*}" \
        --set-string "image.tag=${AGENT_IMAGE##*:}" \
        --set-string "llm.provider=${provider}"

    if [ "$provider" = ollama ]
    then
        url=$(ollama_url)
        echo "The agent reaches Ollama at ${url}."
        if [ -z "${OLLAMA_URL:-}" ] && ! is_docker_desktop && ! ollama_answers "$url"
        then
            echo "Warning: Ollama does not answer on ${url}. Run make ollama-bridge in a separate" >&2
            echo "terminal, or let Ollama listen on all addresses, as docs/path-a-kind-ollama.md describes." >&2
            echo "Until then, the agent writes its reports from the evidence without the model." >&2
        fi
        set -- "$@" --set-string "llm.baseUrl=${url}"
    else
        echo "The agent uses the ${provider} LLM provider."
    fi

    if [ -n "${LLM_MODEL:-}" ]
    then
        set -- "$@" --set-string "llm.model=${LLM_MODEL}"
    fi
    # Without these variables, the agent uses the time limits of its provider.
    if [ -n "${LLM_TIMEOUT_SECONDS:-}" ]
    then
        set -- "$@" --set "llm.timeoutSeconds=${LLM_TIMEOUT_SECONDS}"
    fi
    if [ -n "${KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS:-}" ]
    then
        set -- "$@" --set "config.agentTimeoutSeconds=${KUBE_TRIAGE_AGENT_TIMEOUT_SECONDS}"
    fi
    # The image ID changes with every build, so a rebuilt image under the same tag
    # replaces the running pod.
    image_id=$(docker image inspect --format '{{.Id}}' "$AGENT_IMAGE" 2>/dev/null || true)
    if [ -n "$image_id" ]
    then
        set -- "$@" --set-string "podAnnotations.kube-triage-agent/image-id=${image_id#sha256:}"
    fi

    helm upgrade --install "$AGENT_RELEASE" "$AGENT_CHART" \
        --kube-context "$KUBE_CONTEXT" \
        --namespace "$AGENT_NAMESPACE" \
        --create-namespace \
        "$@" \
        --wait \
        --timeout 5m
    kubectl --context "$KUBE_CONTEXT" --namespace "$AGENT_NAMESPACE" get pods
}

follow_logs() {
    require_cluster
    kubectl --context "$KUBE_CONTEXT" --namespace "$AGENT_NAMESPACE" \
        logs --follow "deployment/${AGENT_RELEASE}"
}

undeploy() {
    require_cluster
    if helm status "$AGENT_RELEASE" --kube-context "$KUBE_CONTEXT" \
        --namespace "$AGENT_NAMESPACE" >/dev/null 2>&1
    then
        helm uninstall "$AGENT_RELEASE" --kube-context "$KUBE_CONTEXT" \
            --namespace "$AGENT_NAMESPACE" --wait
    else
        echo "The release ${AGENT_RELEASE} is not installed."
    fi
    kubectl --context "$KUBE_CONTEXT" delete namespace "$AGENT_NAMESPACE" --ignore-not-found
}

case "${1:-}" in
    image)
        build_image
        ;;
    load)
        load_image
        ;;
    deploy)
        deploy
        ;;
    logs)
        follow_logs
        ;;
    undeploy)
        undeploy
        ;;
    *)
        echo "Usage: $0 image|load|deploy|logs|undeploy" >&2
        exit 2
        ;;
esac
