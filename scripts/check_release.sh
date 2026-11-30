#!/bin/sh
# Check that a release tag matches the version of the Python package and the version and
# app version of the Helm chart. Print the version without the leading v.
# Usage: scripts/check_release.sh TAG
set -eu

. "$(dirname "$0")/lib.sh"

tag="${1:-}"
if ! echo "$tag" | grep -Eq '^v[0-9]+\.[0-9]+\.[0-9]+$'
then
    echo "The tag '${tag}' does not have the form vMAJOR.MINOR.PATCH." >&2
    exit 1
fi
version="${tag#v}"

package_version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml | head -n 1)
chart_version=$(sed -n 's/^version: *//p' "${AGENT_CHART}/Chart.yaml")
app_version=$(sed -n 's/^appVersion: *//p' "${AGENT_CHART}/Chart.yaml" | tr -d '"')

failures=0
# expect NAME ACTUAL: compare a version from the repository with the version of the tag.
expect() {
    if [ "$2" != "$version" ]
    then
        echo "The ${1} is '${2}', but the tag ${tag} requires ${version}." >&2
        failures=$((failures + 1))
    fi
}

expect "version in pyproject.toml" "$package_version"
expect "version in ${AGENT_CHART}/Chart.yaml" "$chart_version"
expect "appVersion in ${AGENT_CHART}/Chart.yaml" "$app_version"

if [ "$failures" -gt 0 ]
then
    exit 1
fi
echo "$version"
