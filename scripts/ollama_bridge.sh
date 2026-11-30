#!/bin/sh
# Forward the kind network gateway to an Ollama that listens only on 127.0.0.1, so that
# the agent pod reaches the model on Linux without a change to the Ollama configuration.
# The bridge runs in the foreground until Ctrl+C.
set -eu

. "$(dirname "$0")/lib.sh"

if is_docker_desktop
then
    echo "Docker Desktop forwards host.docker.internal to the host, so no bridge is needed."
    echo "The agent reaches Ollama at http://host.docker.internal:${OLLAMA_PORT}."
    exit 0
fi

if ! command -v socat >/dev/null 2>&1
then
    echo "socat is not installed. Install it with:" >&2
    echo "  sudo apt install socat" >&2
    echo "On a distribution without apt, install the socat package of its package manager." >&2
    exit 1
fi

gateway=$(kind_gateway)
if [ -z "$gateway" ]
then
    echo "The kind Docker network does not exist. Run make cluster first." >&2
    exit 1
fi

local_url="http://127.0.0.1:${OLLAMA_PORT}"
bridge_url="http://${gateway}:${OLLAMA_PORT}"

if command -v curl >/dev/null 2>&1 && ! ollama_answers "$local_url"
then
    echo "Ollama does not answer on ${local_url}. Start Ollama first." >&2
    exit 1
fi

if ollama_answers "$bridge_url"
then
    echo "Ollama already answers on ${bridge_url}, so no bridge is needed."
    exit 0
fi

echo "Forwarding ${gateway}:${OLLAMA_PORT} to 127.0.0.1:${OLLAMA_PORT}."
echo "The agent reaches Ollama at ${bridge_url}. Press Ctrl+C to stop the bridge."
exec socat "TCP-LISTEN:${OLLAMA_PORT},bind=${gateway},reuseaddr,fork" \
    "TCP:127.0.0.1:${OLLAMA_PORT}"
