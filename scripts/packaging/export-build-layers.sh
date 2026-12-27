#!/usr/bin/env bash
set -euo pipefail

layers_to="$1"
shift
builder="layers-$$"
trap 'docker buildx rm "$builder" >/dev/null 2>&1 || true' EXIT
docker buildx create --name "$builder" --driver docker-container --driver-opt network=host \
  --driver-opt image=mirror.gcr.io/moby/buildkit:v0.34.0 >/dev/null
docker buildx build --builder "$builder" --cache-to "$layers_to" "$@"
