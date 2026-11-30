#!/bin/sh
# Print every Makefile target that has a "## description" comment.
set -eu

makefile="${1:-Makefile}"

printf 'Usage: make <target>\n\nTargets:\n'
awk 'BEGIN { FS = ":.*## " } /^[a-zA-Z0-9_-]+:.*## / { printf "  %-14s %s\n", $1, $2 }' "$makefile"
