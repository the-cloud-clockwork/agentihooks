#!/usr/bin/env bash
set -euo pipefail

error="$RUNNER_TEMP/pull.err"
if docker pull -q "$IMAGE" 2> "$error"; then
  echo "new=false" >> "$GITHUB_OUTPUT"
elif ! grep -qE 'not found|manifest unknown' "$error"; then
  cat "$error" >&2
  exit 1
else
  docker buildx build --load --provenance=false -t "$IMAGE" "$(dirname "$0")"
  echo "new=true" >> "$GITHUB_OUTPUT"
fi
