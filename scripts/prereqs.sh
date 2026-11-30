#!/bin/sh
# Check that the tools for the local environment are installed.
set -eu

missing=0

check_tool() {
    name="$1"
    url="$2"
    if command -v "$name" >/dev/null 2>&1
    then
        printf '  %-8s found\n' "$name"
    else
        printf '  %-8s missing, install it from %s\n' "$name" "$url"
        missing=1
    fi
}

echo "Checking prerequisites:"
check_tool docker https://docs.docker.com/get-started/get-docker/
check_tool kind https://kind.sigs.k8s.io/docs/user/quick-start/#installation
check_tool kubectl https://kubernetes.io/docs/tasks/tools/
check_tool helm https://helm.sh/docs/intro/install/
check_tool uv https://docs.astral.sh/uv/getting-started/installation/

if command -v docker >/dev/null 2>&1 && ! docker info >/dev/null 2>&1
then
    echo "The docker command is installed, but the Docker daemon is not reachable. Start Docker and try again."
    missing=1
fi

if [ "$missing" -ne 0 ]
then
    exit 1
fi
echo "All prerequisites are installed."
